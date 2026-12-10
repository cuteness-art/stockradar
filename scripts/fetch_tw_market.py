import json
import math
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timezone, timedelta
import requests
import yfinance as yf

TW_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

# 一般股票（4 碼數字）與 ETF（00 開頭、可帶字母後綴，如 00878、006208、00679B）。
# 排除 6 碼數字的權證等商品，避免污染成交值排行與強勢股清單。
STOCK_CODE_VALID_RE = re.compile(r"^(\d{4}|00\d{3,4}[A-Z]?)$")

# 證交所當日盤後端點（多組依序嘗試，皆失敗才退回延遲約半天的 OpenAPI）
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TWSE_RWD_DAY_ALL_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL"
TWSE_CLASSIC_DAY_ALL_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=json"
TWSE_OPENAPI_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"

# 櫃買中心 OpenAPI：上櫃股票日收盤行情與櫃買指數歷史資料
TPEX_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
TPEX_INDEX_URL = "https://www.tpex.org.tw/openapi/v1/tpex_index"

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
TWSE_SITE_HEADERS = {
    **HTTP_HEADERS,
    "Referer": "https://www.twse.com.tw/zh/trading/historical/mi-index.html",
}

INDEX_ORDER = ["加權指數", "櫃買指數", "日經225"]
YF_INDEX_TICKERS = [
    {"symbol": "^TWII", "name": "加權指數"},
    {"symbol": "^N225", "name": "日經225"},
]

JP_LIST = [
    ("6857.T", "Advantest 愛德萬", "東證"),
    ("8035.T", "Tokyo Electron 東京威力", "東證"),
    ("9984.T", "SoftBank 軟銀集團", "東證"),
    ("7203.T", "Toyota 豐田汽車", "東證"),
    ("6758.T", "Sony 索尼", "東證"),
    ("8306.T", "MUFG 三菱日聯", "東證"),
    ("7011.T", "三菱重工", "東證"),
    ("9983.T", "Fast Retailing 迅銷", "東證"),
]

KR_LIST = [
    ("005930.KS", "Samsung 三星電子", "韓股"),
    ("000660.KS", "SK Hynix SK海力士", "韓股"),
    ("373220.KS", "LG Energy Solution", "韓股"),
    ("005380.KS", "Hyundai 現代汽車", "韓股"),
    ("035420.KS", "NAVER", "韓股"),
    ("068270.KS", "Celltrion", "韓股"),
]


def now_str():
    return datetime.now(TW_TZ).strftime("%Y/%m/%d %H:%M:%S")


def is_valid_num(val):
    return isinstance(val, (int, float)) and math.isfinite(val)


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
    """原子寫入 JSON 並禁止 NaN/Infinity，避免中斷造成檔案損毀"""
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


def pick(row, *keys):
    """依序嘗試多個欄位名稱，回傳第一個存在的值（容錯 API 欄位差異）"""
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def parse_market_date(raw):
    """解析民國(yyyMMdd / yyy/M/d)或西元(yyyyMMdd / yyyy/M/d)日期，回傳 YYYY/MM/DD；失敗回傳 None"""
    text = str(raw or "").strip()
    if not text:
        return None
    m = re.match(r"^(\d{2,4})[/\-.](\d{1,2})[/\-.](\d{1,2})$", text)
    try:
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if y < 1911:
                y += 1911
        else:
            digits = re.sub(r"\D", "", text)
            if len(digits) == 7:
                y, mo, d = int(digits[:3]) + 1911, int(digits[3:5]), int(digits[5:7])
            elif len(digits) == 8:
                y, mo, d = int(digits[:4]), int(digits[4:6]), int(digits[6:8])
            else:
                return None
        return datetime(y, mo, d).strftime("%Y/%m/%d")
    except ValueError:
        return None


def dominant_date(rows, *date_keys):
    counter = Counter()
    for r in rows:
        if not isinstance(r, dict):
            continue
        d = parse_market_date(pick(r, *date_keys))
        if d:
            counter[d] += 1
    return counter.most_common(1)[0][0] if counter else None


def parse_twse_float(raw):
    """解析證交所／櫃買數值欄位；遇 '---'、'除息'、'除權' 等非數值標記時回傳 None 而非拋錯"""
    cleaned = str(raw or "").strip().replace(",", "").replace("+", "").replace("X", "")
    if cleaned in ("", "-", "--", "---"):
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _get_json_with_diag(url, headers=None, params=None, timeout=20):
    """發送 GET 並解析 JSON；若伺服器回傳空內容或 HTML（如 WAF 攔截），附帶診斷摘要拋錯"""
    resp = requests.get(url, headers=headers or HTTP_HEADERS, params=params, timeout=timeout)
    resp.raise_for_status()
    try:
        return resp.json()
    except ValueError as e:
        ctype = resp.headers.get("Content-Type", "")
        snippet = re.sub(r"\s+", " ", (resp.text or "")[:120]).strip()
        raise ValueError(f"Non-JSON response (HTTP {resp.status_code}, {ctype!r}, body={snippet!r})") from e


def fetch_tpex_index():
    """直接從櫃買中心 OpenAPI 抓取櫃買指數收盤價與漲跌（取代已失效的 Yahoo ^TWOII）"""
    rows = _get_json_with_diag(TPEX_INDEX_URL)
    if not isinstance(rows, list):
        raise ValueError("Unexpected TPEx index response format")

    points = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        dt = parse_market_date(pick(r, "Date", "date", "日期"))
        close = parse_twse_float(pick(r, "Close", "ClosingIndex", "close", "收盤指數"))
        if dt and close is not None and close > 0:
            points.append((dt, close))

    if len(points) < 2:
        raise ValueError("TPEx index returned fewer than 2 valid trading days")

    points.sort(key=lambda x: x[0])
    _, prev = points[-2]
    _, close = points[-1]
    diff = close - prev
    pct = (diff / prev) * 100
    return {
        "name": "櫃買指數",
        "price": round(close, 2),
        "change": round(diff, 2),
        "change_pct": round(pct, 2),
    }


def fetch_indices():
    """抓取加權指數、櫃買指數、日經225，回傳 (成功清單, 失敗名稱清單)"""
    results_map = {}
    failed = []

    for item in YF_INDEX_TICKERS:
        try:
            t = yf.Ticker(item["symbol"])
            hist = t.history(period="5d")
            closes = hist["Close"].dropna()
            if len(closes) >= 2:
                close = float(closes.iloc[-1])
                prev = float(closes.iloc[-2])
                if is_valid_num(close) and is_valid_num(prev) and prev > 0:
                    diff = close - prev
                    pct = (diff / prev) * 100
                    results_map[item["name"]] = {
                        "name": item["name"],
                        "price": round(close, 2),
                        "change": round(diff, 2),
                        "change_pct": round(pct, 2),
                    }
                    continue
            print(f"[WARN] Index {item['symbol']} returned insufficient data")
            failed.append(item["name"])
        except Exception as e:
            print(f"[WARN] Index {item['symbol']} failed: {e}")
            failed.append(item["name"])

    try:
        results_map["櫃買指數"] = fetch_tpex_index()
    except Exception as e:
        print(f"[WARN] Index TPEx OpenAPI failed: {e}")
        failed.append("櫃買指數")

    ordered = [results_map[name] for name in INDEX_ORDER if name in results_map]
    return ordered, failed


def build_stock(code, name, market, close_raw, change_raw, value_raw, volume_raw):
    """把原始欄位轉成統一格式；收盤價無效時回傳 None"""
    close = parse_twse_float(close_raw)
    change = parse_twse_float(change_raw)
    trade_val = parse_twse_float(value_raw)
    trade_vol = parse_twse_float(volume_raw)
    if close is None or close <= 0:
        return None
    change = change if change is not None else 0.0
    trade_val = trade_val if trade_val is not None else 0.0
    trade_vol = trade_vol if trade_vol is not None else 0.0

    prev = close - change
    pct = (change / prev * 100) if prev > 0 else 0.0
    if not is_valid_num(pct):
        pct = 0.0

    return {
        "code": code,
        "name": name,
        "market": market,
        "price": round(close, 2),
        "change": round(change, 2),
        "change_pct": round(pct, 2),
        "turnover_yi": round(trade_val / 1e8, 1),  # 億元
        "volume_lots": int(trade_vol // 1000),      # 張數
    }


def _combine_mi_index_change(dir_raw, diff_raw):
    """合併 MI_INDEX 的「漲跌(+/-)」HTML 符號與「漲跌價差」數值"""
    dir_txt = re.sub(r"<[^>]+>", "", str(dir_raw or "")).strip()
    if "X" in dir_txt.upper() or "除" in dir_txt:
        return None
    mag = parse_twse_float(diff_raw)
    if mag is None:
        return None
    if "-" in dir_txt:
        return -abs(mag)
    if "+" in dir_txt:
        return abs(mag)
    return mag


def _parse_twse_mi_index_payload(payload):
    """解析證交所 MI_INDEX JSON 回應"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        stat = payload.get("stat") if isinstance(payload, dict) else type(payload).__name__
        raise ValueError(f"MI_INDEX stat={stat!r}")

    target_table = None
    for tbl in payload.get("tables") or []:
        if not isinstance(tbl, dict):
            continue
        fields = [str(f).strip() for f in (tbl.get("fields") or [])]
        if "證券代號" in fields and "收盤價" in fields and "成交金額" in fields:
            target_table = tbl
            break
    if not target_table:
        raise ValueError("MI_INDEX response missing daily quote table")

    fields = [str(f).strip() for f in target_table.get("fields", [])]
    col = {name: idx for idx, name in enumerate(fields)}
    idx_code = col["證券代號"]
    idx_name = col["證券名稱"]
    idx_vol = col["成交股數"]
    idx_val = col["成交金額"]
    idx_close = col["收盤價"]
    idx_dir = col.get("漲跌(+/-)")
    idx_chg = col.get("漲跌價差")
    req_indices = [i for i in (idx_code, idx_name, idx_vol, idx_val, idx_close, idx_dir, idx_chg) if i is not None]
    min_len = max(req_indices) + 1

    stocks = []
    for r in target_table.get("data") or []:
        if not isinstance(r, list) or len(r) < min_len:
            continue
        code = str(r[idx_code] or "").strip()
        name = str(r[idx_name] or "").strip()
        if not name or not STOCK_CODE_VALID_RE.match(code):
            continue
        if idx_dir is not None and idx_chg is not None:
            chg_val = _combine_mi_index_change(r[idx_dir], r[idx_chg])
        elif idx_chg is not None:
            chg_val = r[idx_chg]
        else:
            chg_val = None
        s = build_stock(code, name, "上市", r[idx_close], chg_val, r[idx_val], r[idx_vol])
        if s:
            stocks.append(s)

    return stocks, parse_market_date(payload.get("date"))


def _parse_twse_day_all_payload(payload):
    """解析證交所 STOCK_DAY_ALL (RWD / 舊版 JSON) 回應"""
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        stat = payload.get("stat") if isinstance(payload, dict) else type(payload).__name__
        raise ValueError(f"STOCK_DAY_ALL stat={stat!r}")

    rows = payload.get("data") or []
    fields = payload.get("fields") or []
    col = {str(name).strip(): idx for idx, name in enumerate(fields)}

    idx_code = col.get("證券代號", 0)
    idx_name = col.get("證券名稱", 1)
    idx_vol = col.get("成交股數", 2)
    idx_val = col.get("成交金額", 3)
    idx_close = col.get("收盤價", 7)
    idx_chg = col.get("漲跌價差", col.get("漲跌", 8))
    min_len = max(idx_code, idx_name, idx_vol, idx_val, idx_close, idx_chg) + 1

    stocks = []
    for r in rows:
        if not isinstance(r, list) or len(r) < min_len:
            continue
        code = str(r[idx_code] or "").strip()
        name = str(r[idx_name] or "").strip()
        if not name or not STOCK_CODE_VALID_RE.match(code):
            continue
        s = build_stock(code, name, "上市", r[idx_close], r[idx_chg], r[idx_val], r[idx_vol])
        if s:
            stocks.append(s)

    return stocks, parse_market_date(payload.get("date"))


def _fetch_twse_openapi():
    """最終備援：證交所 OpenAPI（從美國機房最穩定，但通常比主站晚約半天更新）"""
    rows = _get_json_with_diag(TWSE_OPENAPI_URL)
    if not isinstance(rows, list):
        raise ValueError("Unexpected TWSE OpenAPI response format")

    stocks = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = str(r.get("Code", "")).strip()
        name = str(r.get("Name", "")).strip()
        if not name or not STOCK_CODE_VALID_RE.match(code):
            continue
        s = build_stock(
            code, name, "上市",
            r.get("ClosingPrice"), r.get("Change"),
            r.get("TradeValue"), r.get("TradeVolume"),
        )
        if s:
            stocks.append(s)
    return stocks, dominant_date(rows, "Date", "date")


def fetch_twse_all(hint_yyyymmdd=None):
    """依序嘗試證交所主站當日盤後端點，失敗時退回 OpenAPI"""
    mi_params = {"response": "json", "type": "ALLBUT0999"}
    if hint_yyyymmdd:
        mi_params["date"] = hint_yyyymmdd

    rwd_params = {"response": "json"}
    if hint_yyyymmdd:
        rwd_params["date"] = hint_yyyymmdd

    candidates = [
        (
            "TWSE MI_INDEX",
            lambda: _parse_twse_mi_index_payload(
                _get_json_with_diag(TWSE_MI_INDEX_URL, headers=TWSE_SITE_HEADERS, params=mi_params)
            ),
        ),
        (
            "TWSE Classic STOCK_DAY_ALL",
            lambda: _parse_twse_day_all_payload(
                _get_json_with_diag(TWSE_CLASSIC_DAY_ALL_URL, headers=TWSE_SITE_HEADERS)
            ),
        ),
        (
            "TWSE RWD STOCK_DAY_ALL",
            lambda: _parse_twse_day_all_payload(
                _get_json_with_diag(TWSE_RWD_DAY_ALL_URL, headers=TWSE_SITE_HEADERS, params=rwd_params)
            ),
        ),
    ]

    for label, fn in candidates:
        try:
            stocks, data_date = fn()
            if stocks:
                print(f"[INFO] TWSE loaded via {label}: {len(stocks)} rows (date={data_date})")
                return stocks, data_date
            print(f"[WARN] {label} returned no valid rows; trying next source.")
        except Exception as e:
            print(f"[WARN] {label} failed ({e}); trying next source.")

    stocks, data_date = _fetch_twse_openapi()
    print(f"[INFO] TWSE loaded via OpenAPI fallback: {len(stocks)} rows (date={data_date})")
    return stocks, data_date


def fetch_tpex_all():
    """從櫃買中心 OpenAPI 取得上櫃個股日收盤行情。回傳 (stocks, data_date)"""
    rows = _get_json_with_diag(TPEX_URL)
    if not isinstance(rows, list):
        raise ValueError("Unexpected TPEx response format")

    stocks = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = str(pick(r, "SecuritiesCompanyCode", "Code") or "").strip()
        name = str(pick(r, "CompanyName", "Name") or "").strip()
        if not name or not STOCK_CODE_VALID_RE.match(code):
            continue
        s = build_stock(
            code, name, "上櫃",
            pick(r, "Close", "ClosingPrice"),
            pick(r, "Change"),
            pick(r, "TransactionAmount", "TradeValue"),
            pick(r, "TradingShares", "TradeVolume"),
        )
        if s:
            stocks.append(s)
    return stocks, dominant_date(rows, "Date", "date")


def compute_distribution(top100):
    """計算成交值前100名的漲跌幅區間分佈"""
    buckets = [
        {"label": ">5%", "count": 0, "type": "up"},
        {"label": "3~5%", "count": 0, "type": "up"},
        {"label": "2~3%", "count": 0, "type": "up"},
        {"label": "1~2%", "count": 0, "type": "up"},
        {"label": "0~1%", "count": 0, "type": "up"},
        {"label": "0%", "count": 0, "type": "flat"},
        {"label": "0~-1%", "count": 0, "type": "down"},
        {"label": "-1~-2%", "count": 0, "type": "down"},
        {"label": "-2~-3%", "count": 0, "type": "down"},
        {"label": "-3~-5%", "count": 0, "type": "down"},
        {"label": "<-5%", "count": 0, "type": "down"},
    ]
    up_cnt = 0
    down_cnt = 0
    for s in top100:
        p = s["change_pct"]
        if p > 5:
            buckets[0]["count"] += 1
            up_cnt += 1
        elif p > 3:
            buckets[1]["count"] += 1
            up_cnt += 1
        elif p > 2:
            buckets[2]["count"] += 1
            up_cnt += 1
        elif p > 1:
            buckets[3]["count"] += 1
            up_cnt += 1
        elif p > 0:
            buckets[4]["count"] += 1
            up_cnt += 1
        elif p == 0:
            buckets[5]["count"] += 1
        elif p >= -1:
            buckets[6]["count"] += 1
            down_cnt += 1
        elif p >= -2:
            buckets[7]["count"] += 1
            down_cnt += 1
        elif p >= -3:
            buckets[8]["count"] += 1
            down_cnt += 1
        elif p >= -5:
            buckets[9]["count"] += 1
            down_cnt += 1
        else:
            buckets[10]["count"] += 1
            down_cnt += 1
    return buckets, up_cnt, down_cnt


def fetch_asian_peers(symbols, currency_div=1e8, unit="億"):
    """抓取日股 / 韓股代表性高成交值標的，回傳 (成功清單, 失敗代碼清單)"""
    out = []
    failed = []
    for sym, name, market in symbols:
        code = sym.split(".")[0]
        try:
            t = yf.Ticker(sym)
            hist = t.history(period="5d").dropna(subset=["Close", "Volume"])
            if len(hist) >= 2:
                close = float(hist["Close"].iloc[-1])
                prev = float(hist["Close"].iloc[-2])
                vol = int(hist["Volume"].iloc[-1])
                if is_valid_num(close) and is_valid_num(prev) and prev > 0:
                    pct = ((close - prev) / prev) * 100
                    turnover = (close * vol) / currency_div
                    out.append({
                        "code": code,
                        "name": name,
                        "market": market,
                        "price": round(close, 2),
                        "change_pct": round(pct, 2),
                        "turnover_yi": round(turnover, 1),
                        "turnover_unit": unit,
                        "volume_lots": vol,  # 日韓為「股數」，前端已以「股」顯示
                    })
                    continue
            print(f"[WARN] Peer {sym} returned insufficient data")
            failed.append(code)
        except Exception as e:
            print(f"[WARN] Peer {sym} failed: {e}")
            failed.append(code)
    out.sort(key=lambda x: x["turnover_yi"], reverse=True)
    return out, failed


def merge_peers_with_fallback(fresh, failed_codes, prev_list, total_count, label):
    """合併新抓取結果與失敗標的的舊資料，並回傳 (合併清單, 過期標記或 None)"""
    if not failed_codes:
        return fresh, None
    prev_map = {
        x["code"]: x for x in (prev_list or [])
        if isinstance(x, dict) and x.get("code")
    }
    merged = list(fresh)
    seen = {x["code"] for x in merged}
    for code in failed_codes:
        if code in prev_map and code not in seen:
            merged.append(prev_map[code])
            seen.add(code)
    merged.sort(key=lambda x: x.get("turnover_yi", 0), reverse=True)
    if len(failed_codes) >= total_count:
        return merged, label
    return merged, f"部分{label}({len(failed_codes)}檔)"


def run():
    print("[INFO] Fetching Taiwan market & indices...")
    prev_intraday = load_json("tw_intraday.json", {})
    prev_after_hours = load_json("after_hours.json", {})
    stale_intraday = []
    stale_after_hours = []

    # 1. 先抓上櫃以取得最新交易日作為提示（上櫃失敗不阻擋上市）
    tpex, tpex_date, tpex_err = [], None, None
    try:
        tpex, tpex_date = fetch_tpex_all()
    except Exception as e:
        tpex_err = e
        print(f"[WARN] TPEx fetch failed, OTC excluded: {e}")

    hint_yyyymmdd = tpex_date.replace("/", "") if tpex_date else None

    # 2. 上市資料：失敗就丟出例外，讓 workflow 變紅，而不是靜默沿用舊資料
    try:
        twse, twse_date = fetch_twse_all(hint_yyyymmdd=hint_yyyymmdd)
    except Exception as e:
        raise RuntimeError(f"TWSE fetch failed: {e}") from e
    if not twse:
        raise RuntimeError("TWSE returned no valid rows; keep previous data untouched.")

    all_tw = list(twse)
    coverage = ["上市"]
    coverage_note = ""
    data_as_of = twse_date

    # 3. 合併上櫃資料（嚴格比對交易日，避免混日）
    if tpex_err is not None:
        coverage_note = "上櫃資料抓取失敗，本次僅含上市股票。"
    elif not tpex:
        print("[WARN] TPEx returned no valid rows; OTC excluded.")
        coverage_note = "上櫃資料本次為空，僅顯示上市股票。"
    elif twse_date and tpex_date and twse_date != tpex_date:
        print(f"[WARN] TPEx date {tpex_date} != TWSE date {twse_date}; OTC excluded to avoid mixing days.")
        coverage_note = f"上櫃資料日期（{tpex_date}）與上市（{twse_date}）不同，已略過上櫃以避免混日。"
    else:
        seen = {s["code"] for s in all_tw}
        all_tw.extend(s for s in tpex if s["code"] not in seen)
        coverage.append("上櫃")
        data_as_of = data_as_of or tpex_date

    # 4. 指數：逐檔容錯，部分或全部失敗時沿用舊值並標記過期
    fresh_indices, failed_indices = fetch_indices()
    fresh_idx_map = {x["name"]: x for x in fresh_indices}
    prev_idx_map = {
        x["name"]: x for x in prev_intraday.get("indices", [])
        if isinstance(x, dict) and x.get("name")
    }
    indices = []
    for name in INDEX_ORDER:
        if name in fresh_idx_map:
            indices.append(fresh_idx_map[name])
        elif name in prev_idx_map:
            indices.append(prev_idx_map[name])
    if failed_indices:
        if len(failed_indices) >= len(INDEX_ORDER):
            stale_intraday.append("指數")
        else:
            stale_intraday.append("指數(" + "/".join(failed_indices) + ")")

    by_turnover = sorted(all_tw, key=lambda x: x["turnover_yi"], reverse=True)
    top100 = by_turnover[:100]
    buckets, up_cnt, down_cnt = compute_distribution(top100)

    # 強勢股篩選條件（收盤資料）：漲幅 >= 5% 且 成交量 >= 3000 張
    # 爆量：成交量 >= 10000 張 且 漲幅 >= 7%
    alerts = []
    for s in all_tw:
        if s["change_pct"] >= 5.0 and s["volume_lots"] >= 3000:
            alerts.append({
                "code": s["code"],
                "name": s["name"],
                "market": s["market"],
                "price": s["price"],
                "change_pct": s["change_pct"],
                "volume": s["volume_lots"],
                "vol_surge": s["volume_lots"] >= 10000 and s["change_pct"] >= 7.0,
            })
    alerts.sort(key=lambda x: (x["change_pct"], x["volume"]), reverse=True)

    save_json_atomic("tw_intraday.json", {
        "updated_at": now_str(),
        "data_as_of": data_as_of,
        "coverage": coverage,
        "coverage_note": coverage_note,
        "stale_sections": stale_intraday,
        "indices": indices,
        "distribution": buckets,
        "up_count": up_cnt,
        "down_count": down_cnt,
        "alerts": alerts[:50],
    })

    # 代碼 -> 名稱對照表：與既有資料合併更新，避免上櫃抓取失敗當天清空上櫃股名稱
    prev_names = load_json("stock_names.json", {}).get("names", {})
    if not isinstance(prev_names, dict):
        prev_names = {}
    # 上櫃名稱與交易日無關：即使上櫃因日期不一致被排除，也要收錄代碼名稱，供新聞比對使用
    codes_in_all = {s["code"] for s in all_tw}
    name_sources = list(all_tw) + [s for s in tpex if s["code"] not in codes_in_all]
    merged_names = {**prev_names, **{s["code"]: s["name"] for s in name_sources}}
    save_json_atomic("stock_names.json", {
        "updated_at": now_str(),
        "names": merged_names,
    })

    jp_fresh, jp_failed = fetch_asian_peers(JP_LIST, currency_div=1e8, unit="億日圓")
    jp_ranks, jp_stale = merge_peers_with_fallback(
        jp_fresh, jp_failed, prev_after_hours.get("jp", []), len(JP_LIST), "日股"
    )
    if jp_stale:
        stale_after_hours.append(jp_stale)

    kr_fresh, kr_failed = fetch_asian_peers(KR_LIST, currency_div=1e8, unit="億韓元")
    kr_ranks, kr_stale = merge_peers_with_fallback(
        kr_fresh, kr_failed, prev_after_hours.get("kr", []), len(KR_LIST), "韓股"
    )
    if kr_stale:
        stale_after_hours.append(kr_stale)

    watch_next_day = [s for s in by_turnover[:150] if s["change_pct"] >= 3.0][:15]
    rs_rank = sorted(by_turnover[:150], key=lambda x: x["change_pct"], reverse=True)[:15]

    save_json_atomic("after_hours.json", {
        "updated_at": now_str(),
        "data_as_of": data_as_of,
        "coverage": coverage,
        "coverage_note": coverage_note,
        "stale_sections": stale_after_hours,
        "tw": by_turnover[:20],
        "jp": jp_ranks,
        "kr": kr_ranks,
        "watch_next_day": watch_next_day,
        "rs_rank": rs_rank,
    })


if __name__ == "__main__":
    run()
