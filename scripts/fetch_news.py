import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup

TW_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

# 題材關鍵字：只放「題材詞」，不放公司名與一般詞彙。
# 凡首尾為英數字者，自動加上英數字邊界檢查（例如 ASIC 不會命中 basic、IC設計不會命中 MAGIC設計），且不分大小寫。
# 想新增題材或詞彙時，請避免「全新、創意、軟體」這類日常用語。
INDUSTRY_KEYWORDS = {
    "AI ASIC (客製化晶片)": ["ASIC", "客製化晶片", "客製化AI晶片"],
    "IC 設計": ["IC設計", "IC 設計"],
    "矽光子 / CPO": ["矽光子", "CPO", "共同封裝光學", "光通訊", "光收發"],
    "先進封裝 / CoWoS": ["CoWoS", "先進封裝", "SoIC", "FOPLP", "面板級封裝"],
    "液冷散熱": ["液冷", "水冷", "浸沒式", "散熱模組", "散熱器"],
    "邊緣 AI (Edge AI)": ["邊緣AI", "Edge AI", "邊緣運算", "工業電腦"],
    "資安 / 軟體": ["資安", "資訊安全", "網路安全"],
    "記憶體": ["記憶體", "DRAM", "NAND", "HBM"],
    "重電 / 綠能": ["重電", "電網", "變壓器"],
    "功率半導體 / 化合物": ["功率半導體", "碳化矽", "氮化鎵", "SiC", "GaN", "砷化鎵"],
}


def _compile_term(term):
    escaped = re.escape(term)
    prefix = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", term[0]) else ""
    suffix = r"(?![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", term[-1]) else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


INDUSTRY_PATTERNS = {
    ind: [_compile_term(t) for t in terms] for ind, terms in INDUSTRY_KEYWORDS.items()
}

# 擷取括號內的四碼台股代碼，相容 (2330)、(2330-TW)、(2330.TW)、(3363-TWO)，且不誤抓 (NVDA-US) 等外股格式
STOCK_CODE_RE = re.compile(r"[\(（](\d{4})(?:\s*[-.]\s*TWO?)?[\)）]", re.IGNORECASE)
LABEL_CODE_RE = re.compile(r"[\(（](\d{4})(?:\s*[-.]\s*TWO?)?[\)）]\s*$", re.IGNORECASE)

# TrendForce 新聞中心文章連結格式：/presscenter/news/YYYYMMDD-NNNNN.html
TRENDFORCE_NEWS_URL = "https://www.trendforce.com.tw/presscenter/news"
TRENDFORCE_LINK_RE = re.compile(r"/presscenter/news/(\d{8})-\d+\.html$", re.IGNORECASE)


def sanitize_url(url):
    """嚴格驗證網址僅允許含合法主機的 https/http 協議，阻擋異常偽協議與控制字元"""
    if not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned or any(ord(ch) < 32 for ch in cleaned):
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme in ("https", "http") and bool(parsed.netloc):
        return cleaned
    return ""


def strip_html(raw_text):
    if not raw_text:
        return ""
    return BeautifulSoup(str(raw_text), "html.parser").get_text(" ", strip=True)


def stable_id(prefix, key_text):
    """使用 SHA-256 產生跨執行一致的固定 ID，避免 Python hash() 隨機化造成重複寫入"""
    digest = hashlib.sha256(key_text.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def now_str():
    return datetime.now(TW_TZ).strftime("%Y/%m/%d %H:%M:%S")


def load_json(filename, default):
    path = os.path.join(DATA_DIR, filename)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[WARN] Failed to load {filename}: {e}")
    return default


def save_json_atomic(filename, payload):
    """原子寫入 JSON 並禁止 NaN/Infinity"""
    path = os.path.join(DATA_DIR, filename)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(tmp_path, path)
        print(f"[OK] Saved {path}")
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def fetch_cnyes_news():
    """抓取鉅亨網台股即時新聞；失敗時丟出例外，由 run() 統一判斷"""
    url = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit=30"
    headers = {"User-Agent": "Mozilla/5.0"}
    items = []
    resp = requests.get(url, headers=headers, timeout=15)
    resp.raise_for_status()
    payload = resp.json() or {}
    data = (payload.get("items") or {}).get("data") or []
    for d in data:
        if not isinstance(d, dict):
            continue
        nid = str(d.get("newsId", "")).strip()
        title = strip_html(d.get("title", ""))
        if not (nid.isdigit() and title):
            continue
        safe_link = sanitize_url(f"https://news.cnyes.com/news/id/{nid}")
        if not safe_link:
            continue
        pub_ts = int(d.get("publishAt", 0) or 0)
        if pub_ts <= 0:
            pub_ts = int(datetime.now(TW_TZ).timestamp())
        dt = datetime.fromtimestamp(pub_ts, TW_TZ)
        items.append({
            "id": f"cnyes_{nid}",
            "title": title,
            "source": "鉅亨網",
            "url": safe_link,
            "published_ts": pub_ts,
            "published_str": dt.strftime("%Y/%m/%d %H:%M:%S"),
            "_summary": strip_html(d.get("summary", "")),
        })
    return items


def parse_trendforce_html(html_text, base_url=TRENDFORCE_NEWS_URL):
    """解析 TrendForce 新聞中心頁面，擷取新聞稿標題、網址、日期與摘要"""
    soup = BeautifulSoup(html_text, "html.parser")
    items = []
    seen_urls = set()

    for a in soup.find_all("a", href=True):
        full_url = sanitize_url(urljoin(base_url, a["href"]))
        if not full_url or full_url in seen_urls:
            continue
        m = TRENDFORCE_LINK_RE.search(urlparse(full_url).path)
        if not m:
            continue

        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            # 某些卡片圖片連結本身無文字，略過待同一文章的文字標題連結處理
            continue

        seen_urls.add(full_url)
        ymd = m.group(1)
        try:
            dt = datetime(
                int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]),
                9, 0, 0, tzinfo=TW_TZ,
            )
        except ValueError:
            dt = datetime.now(TW_TZ)

        # 嘗試從所屬卡片區塊抓取簡短摘要，供題材關鍵字比對
        summary = ""
        parent = a.find_parent(["li", "article", "div"])
        if parent:
            parent_text = parent.get_text(" ", strip=True)
            if len(parent_text) > len(title) + 10:
                summary = parent_text.replace(title, "", 1).strip()[:300]

        items.append({
            "id": stable_id("tf", full_url),
            "title": title,
            "source": "TrendForce",
            "url": full_url,
            "published_ts": int(dt.timestamp()),
            "published_str": dt.strftime("%Y/%m/%d %H:%M:%S"),
            "_summary": summary,
        })
        if len(items) >= 15:
            break

    return items


def fetch_trendforce_news():
    """直接抓取 TrendForce 新聞中心頁面（取代已 404 的舊版 /news/rss）"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    }
    resp = requests.get(TRENDFORCE_NEWS_URL, headers=headers, timeout=15)
    resp.raise_for_status()
    return parse_trendforce_html(resp.text, base_url=TRENDFORCE_NEWS_URL)


def extract_industries(text):
    return [
        ind for ind, patterns in INDUSTRY_PATTERNS.items()
        if any(p.search(text) for p in patterns)
    ]


def extract_stock_codes(text, names):
    """擷取括號內的四碼台股代碼；若已有代碼對照表，僅接受表內代碼（過濾年份等雜訊）"""
    codes = []
    for code in STOCK_CODE_RE.findall(text):
        if names and code not in names:
            continue
        if code not in codes:
            codes.append(code)
    return codes[:5]


def stock_label(code, names):
    name = names.get(code)
    return f"{name} ({code})" if name else code


def codes_of_item(item):
    """取得既有項目的代碼清單（相容舊版以「名稱 (代碼)」字串儲存的資料）"""
    if item.get("lead_codes"):
        return list(item["lead_codes"])
    codes = []
    for label in item.get("lead_stocks", []):
        m = LABEL_CODE_RE.search(str(label))
        code = m.group(1) if m else (str(label) if re.fullmatch(r"\d{4}", str(label)) else None)
        if code and code not in codes:
            codes.append(code)
    return codes


def run():
    print("[INFO] Fetching Taiwan stock news & hot clusters...")
    names = load_json("stock_names.json", {}).get("names", {})
    if not isinstance(names, dict):
        names = {}
    if not names:
        print("[WARN] stock_names.json is empty; please run '--task tw' to populate stock names.")

    # 兩個來源分開抓；只有「全部失敗或皆為空」才視為錯誤，避免用舊資料假裝更新成功
    fetch_status = {}
    failed_sources = []
    new_items = []
    for label, fn in (("鉅亨網", fetch_cnyes_news), ("TrendForce", fetch_trendforce_news)):
        try:
            got = fn()
            fetch_status[label] = len(got)
            if not got:
                failed_sources.append(label)
            new_items.extend(got)
        except Exception as e:
            print(f"[WARN] {label} fetch failed: {e}")
            fetch_status[label] = 0
            failed_sources.append(label)
    if not new_items:
        raise RuntimeError("No news fetched from any source; keep previous data untouched.")

    # 1. 台股新聞：合併既有資料並保留近 15 天（移除內部暫存 _summary 減少體積）
    existing_news = load_json("tw_news.json", {"items": []}).get("items", [])
    merged_map = {item["id"]: item for item in existing_news if isinstance(item, dict) and item.get("id")}
    for item in new_items:
        merged_map[item["id"]] = {
            "id": item["id"],
            "title": item["title"],
            "source": item["source"],
            "url": item["url"],
            "published_ts": item["published_ts"],
            "published_str": item["published_str"],
        }

    cutoff_ts = int((datetime.now(TW_TZ) - timedelta(days=15)).timestamp())
    kept_news = [v for v in merged_map.values() if v.get("published_ts", 0) >= cutoff_ts]
    kept_news.sort(key=lambda x: x.get("published_ts", 0), reverse=True)

    save_json_atomic("tw_news.json", {
        "updated_at": now_str(),
        "retention_days": 15,
        "fetch_status": fetch_status,
        "failed_sources": failed_sources,
        "items": kept_news[:300],
    })

    # 2. 熱門族群：保存題材與指標主流股
    existing_hc = load_json("hot_clusters.json", {"items": []}).get("items", [])
    hc_map = {item["id"]: item for item in existing_hc if isinstance(item, dict) and item.get("id")}

    for item in new_items:
        full_text = f"{item['title']} {item.get('_summary', '')}"
        industries = extract_industries(full_text)
        codes = extract_stock_codes(full_text, names)
        is_hot = (
            bool(industries)
            or "焦點股" in item["title"]
            or "熱門族群" in item["title"]
            or "漲停" in item["title"]
        )
        if is_hot:
            hc_map[item["id"]] = {
                "id": item["id"],
                "title": item["title"],
                "source": item["source"],
                "url": item["url"],
                "published_ts": item["published_ts"],
                "published_str": item["published_str"],
                "date_tag": item["published_str"].split(" ")[0],
                "industries": industries,
                "lead_codes": codes,
                "lead_stocks": [stock_label(c, names) for c in codes],
                "is_valid_theme": bool(codes),
            }

    # 僅在對照表已有資料時重寫既有項目的指標股標籤並過濾非股票代碼（避免 news 先於 tw 執行時洗掉既有名稱）
    if names:
        for it in hc_map.values():
            codes = [c for c in codes_of_item(it) if c in names]
            it["lead_codes"] = codes
            it["lead_stocks"] = [stock_label(c, names) for c in codes]
            it["is_valid_theme"] = bool(codes)

    all_hc = sorted(hc_map.values(), key=lambda x: x.get("published_ts", 0), reverse=True)

    # 統計子產業提及排行（一週 / 一個月 / 三個月）
    now_ts = int(datetime.now(TW_TZ).timestamp())
    windows = {"1w": 7 * 86400, "1m": 30 * 86400, "3m": 90 * 86400}
    industry_stats = {}
    for key, sec in windows.items():
        counter = Counter()
        latest_date = {}
        for item in all_hc:
            if now_ts - item.get("published_ts", 0) <= sec:
                for ind in item.get("industries", []):
                    counter[ind] += 1
                    d_str = item.get("date_tag", "")[5:]  # MM/DD
                    if ind not in latest_date:
                        latest_date[ind] = d_str
        industry_stats[key] = [
            {"name": name, "count": cnt, "latest": latest_date.get(name, "")}
            for name, cnt in counter.most_common(10)
        ]

    # 統計指標主流股提及排行：以「代碼」計數，同一檔不會被拆成多筆
    stock_counter = Counter()
    for item in all_hc:
        for code in codes_of_item(item):
            stock_counter[code] += 1
    top_stocks = [
        {"name": stock_label(code, names), "count": cnt}
        for code, cnt in stock_counter.most_common(20)
    ]

    save_json_atomic("hot_clusters.json", {
        "updated_at": now_str(),
        "fetch_status": fetch_status,
        "failed_sources": failed_sources,
        "industry_stats": industry_stats,
        "top_stocks": top_stocks,
        "items": all_hc[:500],
    })


if __name__ == "__main__":
    run()
