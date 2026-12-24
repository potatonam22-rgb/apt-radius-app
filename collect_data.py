import os
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

import requests
from dotenv import load_dotenv

load_dotenv()
DATA_GO_KR_KEY = os.getenv("DATA_GO_KR_KEY")
KAKAO_REST_KEY = os.getenv("KAKAO_REST_KEY")
DB_PATH = "apt_data.db"

# 1차 테스트 지역: 도화동 반경 5km 인접 구 (법정동 코드 5자리)
REGIONS = {
    "인천 미추홀구": "28177",
    "인천 동구": "28140",
    "인천 남동구": "28200",
}

TRADE_URL = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
RENT_URL = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"


def get_recent_months(count=3):
    months = []
    cur = datetime.now().replace(day=1)
    for _ in range(count):
        months.append(cur.strftime("%Y%m"))
        cur = (cur - timedelta(days=1)).replace(day=1)
    return months


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DROP TABLE IF EXISTS trades")
    c.execute("""
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            apt_name TEXT,
            trade_type TEXT,
            area_m2 REAL,
            price_man INTEGER,
            deal_date TEXT,
            lat REAL,
            lon REAL
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS geocode_cache (
            address TEXT PRIMARY KEY,
            lat REAL,
            lon REAL
        )
    """)
    conn.commit()
    return conn


def geocode_cached(conn, address):
    c = conn.cursor()
    c.execute("SELECT lat, lon FROM geocode_cache WHERE address = ?", (address,))
    row = c.fetchone()
    if row:
        return row[0], row[1]

    url = "https://dapi.kakao.com/v2/local/search/address.json"
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}
    try:
        res = requests.get(url, headers=headers, params={"query": address}, timeout=5)
        docs = res.json().get("documents", [])
        if docs:
            lat, lon = float(docs[0]["y"]), float(docs[0]["x"])
            c.execute("INSERT OR REPLACE INTO geocode_cache VALUES (?, ?, ?)", (address, lat, lon))
            conn.commit()
            return lat, lon
    except Exception:
        pass
    return None, None


def fetch_xml(url, lawd_cd, deal_ymd):
    params = {
        "serviceKey": DATA_GO_KR_KEY,
        "LAWD_CD": lawd_cd,
        "DEAL_YMD": deal_ymd,
        "numOfRows": 1000,
        "pageNo": 1,
    }
    res = requests.get(url, params=params, timeout=15)
    root = ET.fromstring(res.content)
    return root.findall(".//item")


def collect_all():
    conn = init_db()
    c = conn.cursor()
    months = get_recent_months(3)
    total_saved = 0

    for region_name, lawd_cd in REGIONS.items():
        for ym in months:
            print(f"[수집 중] {region_name} ({lawd_cd}) - {ym}")

            # 1) 매매
            for item in fetch_xml(TRADE_URL, lawd_cd, ym):
                apt_name = (item.findtext("aptNm") or "").strip()
                umd = (item.findtext("umdNm") or "").strip()
                jibun = (item.findtext("jibun") or "").strip()
                area = float((item.findtext("excluUseAr") or "0").strip() or 0)
                price_str = (item.findtext("dealAmount") or "0").replace(",", "").strip()
                price_man = int(price_str) if price_str.isdigit() else 0
                y = (item.findtext("dealYear") or "").strip()
                m = (item.findtext("dealMonth") or "").strip().zfill(2)
                d = (item.findtext("dealDay") or "").strip().zfill(2)

                addr = f"{region_name} {umd} {jibun}"
                lat, lon = geocode_cached(conn, addr)
                if lat and lon:
                    c.execute(
                        "INSERT INTO trades (apt_name, trade_type, area_m2, price_man, deal_date, lat, lon) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (apt_name, "매매", area, price_man, f"{y}-{m}-{d}", lat, lon),
                    )
                    total_saved += 1

            # 2) 전월세
            for item in fetch_xml(RENT_URL, lawd_cd, ym):
                apt_name = (item.findtext("aptNm") or "").strip()
                umd = (item.findtext("umdNm") or "").strip()
                jibun = (item.findtext("jibun") or "").strip()
                area = float((item.findtext("excluUseAr") or "0").strip() or 0)
                deposit_str = (item.findtext("deposit") or "0").replace(",", "").strip()
                monthly_str = (item.findtext("monthlyRent") or "0").replace(",", "").strip()
                deposit = int(deposit_str) if deposit_str.isdigit() else 0
                monthly = int(monthly_str) if monthly_str.isdigit() else 0
                trade_type = "월세" if monthly > 0 else "전세"
                y = (item.findtext("dealYear") or "").strip()
                m = (item.findtext("dealMonth") or "").strip().zfill(2)
                d = (item.findtext("dealDay") or "").strip().zfill(2)

                addr = f"{region_name} {umd} {jibun}"
                lat, lon = geocode_cached(conn, addr)
                if lat and lon:
                    c.execute(
                        "INSERT INTO trades (apt_name, trade_type, area_m2, price_man, deal_date, lat, lon) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (apt_name, trade_type, area, deposit, f"{y}-{m}-{d}", lat, lon),
                    )
                    total_saved += 1

            conn.commit()
            time.sleep(0.2)

    conn.close()
    print(f"\n수집 완료! 총 {total_saved}건이 {DB_PATH}에 저장되었습니다.")


if __name__ == "__main__":
    collect_all()