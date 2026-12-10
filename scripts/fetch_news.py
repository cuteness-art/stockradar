import hashlib
import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlparse
import requests
from bs4 import BeautifulSoup

TW_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

# 題材關鍵字：只放「題材詞」，不放公司名與一般詞彙。
# 凡首尾為英數字者，自動加上英數字邊界檢查（例如 ASIC 不會命中 basic、IC設計不會命中 MAGIC設計），且不分大小寫。
INDUSTRY_KEYWORDS = {
    "AI ASIC (客製化晶片)": ["ASIC", "客製化晶片", "客製化AI晶片"],
    "IC 設計": ["IC設計", "IC 設計"],
    "矽光子 / CPO": ["矽光子", "CPO", "共同封裝光學", "光通訊", "光收發"],
    "先進封裝 / CoWoS": ["CoWoS", "先進封裝", "SoIC", "FOPLP", "面板級封裝"],
    "半導體設備": ["半導體設備"],
    "液冷散熱": ["液冷", "水冷", "浸沒式", "散熱模組", "散熱器", "散熱"],
    "機器人 / 自動化": ["機器人", "人形機器人", "工具機", "自動化"],
    "邊緣 AI (Edge AI)": ["邊緣AI", "Edge AI", "邊緣運算", "工業電腦"],
    "低軌衛星 / 軍工": ["低軌衛星", "衛星", "航太", "軍工", "無人機"],
    "資安 / 軟體": ["資安", "資訊安全", "網路安全", "軟體"],
    "記憶體": ["記憶體", "DRAM", "NAND", "HBM"],
    "被動元件": ["被動元件", "MLCC"],
    "PCB / 載板": ["PCB", "載板", "ABF", "銅箔基板", "CCL"],
    "生技醫療": ["生技", "生醫", "新藥", "醫療科技"],
    "重電 / 綠能": ["重電", "電網", "變壓器", "綠能", "儲能"],
    "功率半導體 / 化合物": ["功率半導體", "碳化矽", "氮化鎵", "SiC", "GaN", "砷化鎵"],
    "千金股 / 高價股": ["千金股", "高價股", "股王", "股后"],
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

# 富聯網（Money-Link）台股即時新聞列表（過濾標題包含《熱門族群》）
MONEYLINK_LIST_URL = "https://ww2.money-link.com.tw/realtimenews/Index.aspx"
MONEYLINK_LINK_RE = re.compile(r"/realtimenews/NewsContent\.aspx", re.IGNORECASE)
MONEYLINK_DATE_RE = re.compile(r"(\d{4}/\d{2}/\d{2})\s+(\d{2}:\d{2})")
# 雙分類掃描：0002=台股新聞（最多 30 頁，防月初營收洗版）、0031=頭條新聞（最多 10 頁）
MONEYLINK_CATEGORIES = (("0002", 30), ("0031", 10))
HOT_CLUSTER_KEYWORD = "《熱門族群》"
HOT_CLUSTER_RETENTION_DAYS = 90

# Google News RSS 關鍵字補漏（與富聯網站內 Google 自訂搜尋同源）
GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
GOOGLE_NEWS_QUERY = 'site:ww2.money-link.com.tw "熱門族群"'
GOOGLE_TITLE_SUFFIX_RE = re.compile(r"\s*[-–—]\s*(?:富聯網|Money[- ]?Link).*$", re.IGNORECASE)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}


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


def normalize_title(title):
    """正規化標題用於跨軌道去重（忽略空白與標點差異）"""
    return re.sub(r"[\s\u3000\-–—·•,，、。!！?？:：;；()（）\[\]【】《》]+", "", str(title or "")).lower()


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


ALLOWED_HOSTS = {
    "ww2.money-link.com.tw",
    "www.trendforce.com.tw",
    "news.cnyes.com",
    "api.cnyes.com",
    "news.google.com",
}
MAX_REDIRECT_HOPS = 3
MONEYLINK_TIME_BUDGET_SEC = 150  # 富聯網爬取總時間上限，避免拖到 workflow 逾時


def is_allowed_host(url):
    """只允許已知新聞網站的主機，避免被頁面內的外部或內網網址牽著走"""
    try:
        return urlparse(str(url)).hostname in ALLOWED_HOSTS
    except ValueError:
        return False


def _safe_get(client, url, **kwargs):
    """GET 並手動處理轉址：每一跳都必須仍在允許主機內，否則拋錯（client 可為 requests 或 Session）"""
    kwargs.pop("allow_redirects", None)
    params = kwargs.pop("params", None)
    current = url
    for _ in range(MAX_REDIRECT_HOPS + 1):
        if not is_allowed_host(current):
            raise ValueError(f"Blocked non-allowlisted host: {urlparse(str(current)).hostname}")
        resp = client.get(current, params=params, allow_redirects=False, **kwargs)
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
            current = urljoin(current, resp.headers["Location"])
            params = None
            continue
        return resp
    raise ValueError("Too many redirects")


def _decode_html_bytes(raw_bytes):
    """依序嘗試 UTF-8 / CP950 / Big5 解碼，避免富聯網頁面出現亂碼"""
    for enc in ("utf-8", "cp950", "big5"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _extract_moneylink_sn(url):
    qs = parse_qs(urlparse(url).query)
    for key in ("SN", "sn", "Sn"):
        vals = qs.get(key)
        if vals and vals[0].strip():
            return vals[0].strip()
    return ""


def _find_moneylink_item_container(anchor):
    """往上尋找單則新聞卡片容器，避免抓到整頁外框"""
    node = anchor.parent
    for _ in range(5):
        if node is None or node.name in ("body", "html"):
            break
        links = [
            a for a in node.find_all("a", href=True)
            if MONEYLINK_LINK_RE.search(a["href"]) and len(a.get_text(strip=True)) >= 6
        ]
        if len(links) == 1:
            return node
        if len(links) > 1:
            break
        node = node.parent
    return anchor.parent


def parse_moneylink_list_html(html_text, base_url=MONEYLINK_LIST_URL):
    """解析富聯網新聞列表頁，僅保留標題包含《熱門族群》的文章"""
    soup = BeautifulSoup(html_text, "html.parser")
    items = []
    oldest_ts = None

    for a in soup.find_all("a", href=True):
        full_url = sanitize_url(urljoin(base_url, a["href"]))
        if not full_url or not is_allowed_host(full_url) or not MONEYLINK_LINK_RE.search(urlparse(full_url).path):
            continue

        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        if len(title) < 6:
            continue

        container = _find_moneylink_item_container(a)
        container_text = container.get_text(" ", strip=True) if container else title
        m_dt = MONEYLINK_DATE_RE.search(container_text)
        if m_dt:
            try:
                dt = datetime.strptime(
                    f"{m_dt.group(1)} {m_dt.group(2)}", "%Y/%m/%d %H:%M"
                ).replace(tzinfo=TW_TZ)
            except ValueError:
                dt = datetime.now(TW_TZ)
        else:
            dt = datetime.now(TW_TZ)

        ts = int(dt.timestamp())
        if oldest_ts is None or ts < oldest_ts:
            oldest_ts = ts

        # 嚴格過濾：標題一定要包含《熱門族群》
        if HOT_CLUSTER_KEYWORD not in title:
            continue

        sn = _extract_moneylink_sn(full_url)
        item_id = f"ml_{sn}" if sn else stable_id("ml", full_url)
        summary = container_text.replace(title, "", 1).strip()[:350]

        items.append({
            "id": item_id,
            "title": title,
            "source": "富聯網",
            "url": full_url,
            "published_ts": ts,
            "published_str": dt.strftime("%Y/%m/%d %H:%M:%S"),
            "_summary": summary,
        })

    return items, oldest_ts


def fetch_moneylink_detail_text(session, url):
    """抓取單篇富聯網《熱門族群》內文（僅針對新收錄文章），以完整擷取股票代碼與族群題材"""
    try:
        resp = _safe_get(session, url, headers=BROWSER_HEADERS, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(_decode_html_bytes(resp.content), "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer"]):
            tag.decompose()
        return soup.get_text(" ", strip=True)[:3000]
    except Exception as e:
        print(f"[WARN] Money-Link detail fetch skipped ({url}): {e}")
        return ""


def fetch_moneylink_hot_clusters(existing_ids=None):
    """第一軌：直接從富聯網台股與頭條即時新聞列表抓取標題包含《熱門族群》的文章"""
    existing_ids = existing_ids or set()
    session = requests.Session()
    collected = {}
    cutoff_ts = int((datetime.now(TW_TZ) - timedelta(days=5)).timestamp())
    fetched_pages = 0
    deadline = time.monotonic() + MONEYLINK_TIME_BUDGET_SEC
    any_category_ok = False

    for ntype, max_pages in MONEYLINK_CATEGORIES:
        for page in range(1, max_pages + 1):
            if time.monotonic() > deadline:
                print("[WARN] Money-Link time budget reached; stop scanning further pages.")
                break
            params = {"NType": ntype, "PGNum": str(page)}
            try:
                resp = _safe_get(session, MONEYLINK_LIST_URL, params=params, headers=BROWSER_HEADERS, timeout=15)
                resp.raise_for_status()
                fetched_pages += 1
                any_category_ok = True
            except Exception as e:
                print(f"[WARN] Money-Link NType={ntype} page {page} fetch failed: {e}")
                break

            page_items, oldest_ts = parse_moneylink_list_html(
                _decode_html_bytes(resp.content), base_url=resp.url
            )
            # 本頁完全解析不到新聞連結（空頁、被擋或已到最後一頁）就不用再往後翻
            if not page_items and oldest_ts is None:
                break
            for item in page_items:
                if item["id"] not in collected:
                    if item["id"] not in existing_ids and time.monotonic() <= deadline:
                        detail_text = fetch_moneylink_detail_text(session, item["url"])
                        if detail_text:
                            item["_summary"] = f"{item.get('_summary', '')} {detail_text}"
                    collected[item["id"]] = item

            # 若本頁最舊文章已超過 5 天前，既有歷史紀錄已保存，無需繼續往後翻頁
            if oldest_ts is not None and oldest_ts < cutoff_ts:
                break
            time.sleep(0.25)

    if not any_category_ok:
        raise RuntimeError("Money-Link list fetch failed across all categories.")

    results = sorted(collected.values(), key=lambda x: x.get("published_ts", 0), reverse=True)
    print(f"[INFO] Money-Link direct scanned {fetched_pages} page(s), matched {len(results)} 《熱門族群》 articles.")
    return results


def parse_google_news_rss_xml(xml_text):
    """解析 Google News RSS XML，僅保留標題包含《熱門族群》的富聯網文章"""
    root = ET.fromstring(xml_text)
    items = []

    for elem in root.findall(".//item"):
        raw_title = (elem.findtext("title") or "").strip()
        title = GOOGLE_TITLE_SUFFIX_RE.sub("", raw_title).strip()
        title = re.sub(r"\s+", " ", title)
        if not title or HOT_CLUSTER_KEYWORD not in title:
            continue

        link = sanitize_url((elem.findtext("link") or "").strip())
        if not link:
            continue

        pub_raw = (elem.findtext("pubDate") or "").strip()
        dt = None
        if pub_raw:
            try:
                parsed_dt = parsedate_to_datetime(pub_raw)
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                dt = parsed_dt.astimezone(TW_TZ)
            except (TypeError, ValueError):
                dt = None
        if dt is None:
            dt = datetime.now(TW_TZ)

        desc = strip_html(elem.findtext("description") or "")[:500]
        norm = normalize_title(title)
        item_id = stable_id("gn", norm or link)

        items.append({
            "id": item_id,
            "title": title,
            "source": "富聯網",
            "url": link,
            "published_ts": int(dt.timestamp()),
            "published_str": dt.strftime("%Y/%m/%d %H:%M:%S"),
            "_summary": desc,
        })

    items.sort(key=lambda x: x.get("published_ts", 0), reverse=True)
    return items


def fetch_moneylink_via_google_rss():
    """第二軌：透過 Google News RSS 關鍵字搜尋補漏，不受富聯網翻頁上限或營收洗版影響"""
    params = {
        "q": GOOGLE_NEWS_QUERY,
        "hl": "zh-TW",
        "gl": "TW",
        "ceid": "TW:zh-Hant",
    }
    resp = _safe_get(requests, GOOGLE_NEWS_RSS_URL, params=params, headers=BROWSER_HEADERS, timeout=15)
    resp.raise_for_status()
    items = parse_google_news_rss_xml(resp.text)
    print(f"[INFO] Google News RSS supplement matched {len(items)} 《熱門族群》 articles.")
    return items


def fetch_cnyes_news():
    """抓取鉅亨網台股即時新聞（供「台股新聞」分頁使用）"""
    url = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit=30"
    headers = {"User-Agent": "Mozilla/5.0"}
    items = []
    resp = _safe_get(requests, url, headers=headers, timeout=15)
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
        if not full_url or full_url in seen_urls or not is_allowed_host(full_url):
            continue
        m = TRENDFORCE_LINK_RE.search(urlparse(full_url).path)
        if not m:
            continue

        title = a.get_text(" ", strip=True)
        if len(title) < 6:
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
    """直接抓取 TrendForce 新聞中心頁面（供「台股新聞」分頁使用）"""
    resp = _safe_get(requests, TRENDFORCE_NEWS_URL, headers=BROWSER_HEADERS, timeout=15)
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
    return codes[:8]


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


def _merge_hot_cluster_record(item, prev, names):
    """合併單筆《熱門族群》文章，保留已收錄項目的原發布時間、題材標籤與提及個股"""
    prev = prev or {}
    full_text = f"{item['title']} {item.get('_summary', '')}"

    prev_industries = [
        ind for ind in (prev.get("industries") or [])
        if isinstance(ind, str) and ind
    ]
    industries = list(dict.fromkeys(prev_industries + extract_industries(full_text)))

    prev_codes = codes_of_item(prev) if prev else []
    new_codes = extract_stock_codes(full_text, names)
    codes = list(dict.fromkeys(prev_codes + new_codes))[:8]

    pub_ts = prev.get("published_ts") or item["published_ts"]
    pub_str = prev.get("published_str") or item["published_str"]
    return {
        "id": item["id"],
        "title": item["title"],
        "source": "富聯網",
        "url": item["url"],
        "published_ts": pub_ts,
        "published_str": pub_str,
        "date_tag": pub_str.split(" ")[0],
        "industries": industries,
        "lead_codes": codes,
        "lead_stocks": [stock_label(c, names) for c in codes],
        "is_valid_theme": True,
    }


def run():
    print("[INFO] Fetching Taiwan stock news & Money-Link 《熱門族群》...")
    names = load_json("stock_names.json", {}).get("names", {})
    if not isinstance(names, dict):
        names = {}
    if not names:
        print("[WARN] stock_names.json is empty; please run '--task tw' to populate stock names.")

    # 1. 台股新聞（鉅亨網 + TrendForce）
    news_fetch_status = {}
    news_failed_sources = []
    new_general_items = []
    for label, fn in (("鉅亨網", fetch_cnyes_news), ("TrendForce", fetch_trendforce_news)):
        try:
            got = fn()
            news_fetch_status[label] = len(got)
            if not got:
                news_failed_sources.append(label)
            new_general_items.extend(got)
        except Exception as e:
            print(f"[WARN] {label} fetch failed: {e}")
            news_fetch_status[label] = 0
            news_failed_sources.append(label)

    if new_general_items:
        existing_news = load_json("tw_news.json", {"items": []}).get("items", [])
        merged_map = {item["id"]: item for item in existing_news if isinstance(item, dict) and item.get("id")}
        for item in new_general_items:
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
            "fetch_status": news_fetch_status,
            "failed_sources": news_failed_sources,
            "items": kept_news[:300],
        })
    else:
        print("[WARN] General news sources returned 0 items; keeping previous tw_news.json.")

    # 2. 熱門族群：雙軌並行（富聯網列表直抓 ＋ Google News RSS 關鍵字補漏），保存近 90 天
    existing_hc = load_json("hot_clusters.json", {"items": []}).get("items", [])
    hc_map = {
        item["id"]: item
        for item in existing_hc
        if isinstance(item, dict)
        and item.get("id")
        and HOT_CLUSTER_KEYWORD in str(item.get("title", ""))
    }

    ml_failed = False
    gn_failed = False
    ml_items = []
    gn_items = []

    # 第一軌：富聯網列表直抓（可抓內文與直連網址）
    try:
        ml_items = fetch_moneylink_hot_clusters(existing_ids=set(hc_map.keys()))
    except Exception as e:
        print(f"[WARN] 富聯網列表直抓失敗: {e}")
        ml_failed = True

    # 第二軌：Google News RSS 關鍵字補漏（不受翻頁上限與營收快訊洗版影響）
    try:
        gn_items = fetch_moneylink_via_google_rss()
    except Exception as e:
        print(f"[WARN] Google News RSS 補漏失敗: {e}")
        gn_failed = True

    hc_fetch_status = {"富聯網": len(ml_items) + len(gn_items)}
    hc_failed_sources = ["富聯網"] if (ml_failed and gn_failed) else []

    # 只有「兩軌都失敗」且沒有任何既有紀錄才視為錯誤
    if hc_failed_sources and not hc_map:
        raise RuntimeError("Both Money-Link direct fetch and Google News RSS failed with no existing records.")

    # 建立正規化標題 -> id 索引，確保跨軌道不重複；若第一軌抓到原本由 Google RSS 補漏的文章，則自動升級為直連版
    title_to_id = {
        normalize_title(it.get("title", "")): item_id
        for item_id, it in hc_map.items()
        if normalize_title(it.get("title", ""))
    }

    # 先寫入第一軌（富聯網直抓，優先權最高）
    for item in ml_items:
        if HOT_CLUSTER_KEYWORD not in item.get("title", ""):
            continue
        norm = normalize_title(item["title"])
        prev = hc_map.get(item["id"])
        existing_same_title_id = title_to_id.get(norm)
        if not prev and existing_same_title_id and existing_same_title_id != item["id"]:
            # 將先前由 Google RSS 補漏的紀錄升級為富聯網直連紀錄
            prev = hc_map.pop(existing_same_title_id, None)
        hc_map[item["id"]] = _merge_hot_cluster_record(item, prev, names)
        if norm:
            title_to_id[norm] = item["id"]

    # 再寫入第二軌（Google News RSS 補漏，僅補進尚未收錄的文章）
    gn_added = 0
    for item in gn_items:
        if HOT_CLUSTER_KEYWORD not in item.get("title", ""):
            continue
        norm = normalize_title(item["title"])
        existing_id = title_to_id.get(norm)
        if existing_id and existing_id in hc_map:
            # 已有直連紀錄或已由 RSS 收錄過，避免重複卡片，僅保留原紀錄
            continue
        hc_map[item["id"]] = _merge_hot_cluster_record(item, hc_map.get(item["id"]), names)
        if norm:
            title_to_id[norm] = item["id"]
        gn_added += 1

    if gn_added:
        print(f"[INFO] Google News RSS supplemented {gn_added} additional 《熱門族群》 article(s).")

    # 若已有股票代碼對照表，同步更新既有項目的代碼名稱標籤
    if names:
        for it in hc_map.values():
            codes = [c for c in codes_of_item(it) if c in names]
            it["lead_codes"] = codes
            it["lead_stocks"] = [stock_label(c, names) for c in codes]
            it["is_valid_theme"] = True

    # 僅保留最近 90 天內的《熱門族群》文章，與上方「三個月」題材統計區間一致
    now_ts = int(datetime.now(TW_TZ).timestamp())
    hc_cutoff_ts = now_ts - HOT_CLUSTER_RETENTION_DAYS * 86400
    all_hc = [
        v for v in hc_map.values()
        if v.get("published_ts", 0) >= hc_cutoff_ts
    ]
    all_hc.sort(key=lambda x: x.get("published_ts", 0), reverse=True)

    # 統計子產業提及排行（一週 / 一個月 / 三個月）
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

    # 統計指標主流股提及排行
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
        "retention_days": HOT_CLUSTER_RETENTION_DAYS,
        "fetch_status": hc_fetch_status,
        "failed_sources": hc_failed_sources,
        "industry_stats": industry_stats,
        "top_stocks": top_stocks,
        "items": all_hc[:500],
    })


if __name__ == "__main__":
    run()
