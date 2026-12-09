import json
import math
import os
import tempfile
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
import yfinance as yf

TW_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)


def now_str():
    return datetime.now(TW_TZ).strftime("%Y/%m/%d %H:%M:%S")


def is_valid_num(val):
    return isinstance(val, (int, float)) and math.isfinite(val)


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


US_WATCHLIST = [
    ("NVDA", "輝達", "NVIDIA Corporation"),
    ("AAPL", "蘋果", "Apple Inc."),
    ("MSFT", "微軟", "Microsoft Corporation"),
    ("AMZN", "亞馬遜", "Amazon.com, Inc."),
    ("GOOGL", "Alphabet", "Alphabet Inc."),
    ("META", "Meta", "Meta Platforms, Inc."),
    ("TSLA", "特斯拉", "Tesla, Inc."),
    ("AVGO", "博通", "Broadcom Inc."),
    ("AMD", "超微半導體", "Advanced Micro Devices, Inc."),
    ("MU", "美光科技", "Micron Technology, Inc."),
    ("TSM", "台積電 ADR", "Taiwan Semiconductor Mfg."),
    ("PLTR", "Palantir", "Palantir Technologies Inc."),
    ("NFLX", "網飛", "Netflix, Inc."),
    ("ORCL", "甲骨文", "Oracle Corporation"),
    ("LLY", "禮來", "Eli Lilly and Company"),
    ("JPM", "摩根大通", "JPMorgan Chase & Co."),
    ("V", "Visa", "Visa Inc."),
    ("WMT", "沃爾瑪", "Walmart Inc."),
    ("COST", "好市多", "Costco Wholesale Corp."),
    ("ARM", "Arm", "Arm Holdings plc"),
    ("INTC", "英特爾", "Intel Corporation"),
    ("QCOM", "高通", "QUALCOMM Incorporated"),
    ("SMCI", "美超微", "Super Micro Computer, Inc."),
    ("COIN", "Coinbase", "Coinbase Global, Inc."),
    ("MSTR", "微策略", "Strategy Inc."),
    ("BRK-B", "波克夏", "Berkshire Hathaway Inc."),
    ("UNH", "聯合健康", "UnitedHealth Group Inc."),
    ("XOM", "埃克森美孚", "Exxon Mobil Corporation"),
    ("CRM", "Salesforce", "Salesforce, Inc."),
    ("UBER", "Uber", "Uber Technologies, Inc."),
]

GLOBAL_WATCHLIST = [
    ("AAPL", "Apple", "apple.com"),
    ("MSFT", "Microsoft", "microsoft.com"),
    ("NVDA", "NVIDIA", "nvidia.com"),
    ("GOOG", "Alphabet (Google)", "google.com"),
    ("AMZN", "Amazon", "amazon.com"),
    ("META", "Meta Platforms", "meta.com"),
    ("TSM", "TSMC", "tsmc.com"),
    ("2222.SR", "Saudi Aramco", "aramco.com"),
    ("AVGO", "Broadcom", "broadcom.com"),
    ("TSLA", "Tesla", "tesla.com"),
    ("BRK-B", "Berkshire Hathaway", "berkshirehathaway.com"),
    ("LLY", "Eli Lilly", "lilly.com"),
    ("WMT", "Walmart", "walmart.com"),
    ("JPM", "JPMorgan Chase", "jpmorganchase.com"),
    ("V", "Visa", "visa.com"),
    ("005930.KS", "Samsung", "samsung.com"),
    ("0700.HK", "Tencent 騰訊", "tencent.com"),
    ("ORCL", "Oracle", "oracle.com"),
    ("MA", "Mastercard", "mastercard.com"),
    ("NFLX", "Netflix", "netflix.com"),
]


def calc_return(series, days_back):
    clean = series.dropna()
    if len(clean) < 2:
        return 0.0
    idx = max(0, len(clean) - 1 - days_back)
    start = float(clean.iloc[idx])
    end = float(clean.iloc[-1])
    if not (is_valid_num(start) and is_valid_num(end) and start > 0):
        return 0.0
    return round(((end - start) / start) * 100, 2)


def calc_ytd(closes):
    """以最新交易日所屬年度的前一年最後收盤價為基準計算 YTD，避免跨年時區錯位"""
    clean = closes.dropna()
    if len(clean) < 1:
        return 0.0
    target_year = int(clean.index[-1].year)
    this_year = clean[clean.index.year == target_year]
    prev_year = clean[clean.index.year < target_year]
    if len(this_year) < 1:
        return 0.0
    base = float(prev_year.iloc[-1]) if len(prev_year) >= 1 else float(this_year.iloc[0])
    end = float(this_year.iloc[-1])
    if not (is_valid_num(base) and is_valid_num(end) and base > 0):
        return 0.0
    return round(((end - base) / base) * 100, 2)


def fetch_fx_to_usd():
    """動態取得非美元幣別對 USD 匯率，失敗時退回預設基準值"""
    rates = {"USD": 1.0, "SAR": 0.2666, "KRW": 0.00072, "HKD": 0.128}
    pairs = {"SAR": "SARUSD=X", "KRW": "KRWUSD=X", "HKD": "HKDUSD=X"}
    for curr, ticker in pairs.items():
        try:
            hist = yf.Ticker(ticker).history(period="5d")
            closes = hist["Close"].dropna()
            if len(closes) >= 1:
                val = float(closes.iloc[-1])
                if is_valid_num(val) and val > 0:
                    rates[curr] = val
        except Exception as e:
            print(f"[WARN] FX {ticker} failed, using fallback: {e}")
    return rates


def fetch_us_rank():
    print("[INFO] Fetching US top 30 turnover ranking...")
    results = []
    for sym, zh_name, en_name in US_WATCHLIST:
        try:
            t = yf.Ticker(sym)
            hist = t.history(period="5d").dropna(subset=["Close", "Volume"])
            if len(hist) >= 2:
                close = float(hist["Close"].iloc[-1])
                prev = float(hist["Close"].iloc[-2])
                vol = int(hist["Volume"].iloc[-1])
                if not (is_valid_num(close) and is_valid_num(prev) and prev > 0):
                    continue
                pct = ((close - prev) / prev) * 100
                est_val_b = (close * vol) / 1e9  # 億美元 (B)
                results.append({
                    "symbol": sym,
                    "zh_name": zh_name,
                    "en_name": en_name,
                    "price": round(close, 2),
                    "change_pct": round(pct, 2),
                    "est_value_b": round(est_val_b, 2),
                    "volume_m": round(vol / 1e6, 2),
                })
        except Exception as e:
            print(f"[WARN] US {sym} failed: {e}")

    if not results:
        raise RuntimeError("No valid US stock data fetched from Yahoo Finance; keep previous data untouched.")

    results.sort(key=lambda x: x["est_value_b"], reverse=True)
    ranked = [{**item, "rank": i} for i, item in enumerate(results[:30], start=1)]
    save_json_atomic("us_rank.json", {
        "updated_at": now_str(),
        "items": ranked,
    })


def fetch_global_cap():
    print("[INFO] Fetching Global market cap ranking...")
    results = []
    fx_rates = fetch_fx_to_usd()

    for sym, name, domain in GLOBAL_WATCHLIST:
        try:
            t = yf.Ticker(sym)
            info = t.fast_info
            mcap = getattr(info, "market_cap", None)
            currency = getattr(info, "currency", "USD") or "USD"
            if not (mcap and is_valid_num(float(mcap)) and float(mcap) > 0):
                continue
            if currency not in fx_rates:
                # 未知幣別不可預設為 USD，否則市值會差好幾倍；直接略過並記錄
                print(f"[WARN] Global {sym}: unsupported currency {currency}, skipped")
                continue
            mcap_usd = float(mcap) * fx_rates[currency]
            if not is_valid_num(mcap_usd):
                continue

            # 改抓 2y 確保 12 月底跨年週末仍包含去年最後一個收盤日
            hist = t.history(period="2y")
            closes = hist["Close"].dropna()
            if len(closes) < 2:
                continue

            r_1m = calc_return(closes, 21)
            r_3m = calc_return(closes, 63)
            r_6m = calc_return(closes, 126)
            r_ytd = calc_ytd(closes)

            results.append({
                "symbol": sym,
                "name": name,
                "domain": domain,
                "market_cap_usd": round(mcap_usd, 2),
                "perf_1m": r_1m,
                "perf_3m": r_3m,
                "perf_6m": r_6m,
                "perf_ytd": r_ytd,
                "detail_url": f"https://finance.yahoo.com/quote/{quote(sym, safe='-.')}",
            })
        except Exception as e:
            print(f"[WARN] Global {sym} failed: {e}")

    if not results:
        raise RuntimeError("No valid global market cap data fetched from Yahoo Finance; keep previous data untouched.")

    results.sort(key=lambda x: x["market_cap_usd"], reverse=True)
    ranked = [{**item, "rank": i} for i, item in enumerate(results, start=1)]
    save_json_atomic("global_cap.json", {
        "updated_at": now_str(),
        "items": ranked,
    })


def run():
    errors = []
    for name, fn in (("us_rank", fetch_us_rank), ("global_cap", fetch_global_cap)):
        try:
            fn()
        except Exception as e:
            print(f"[ERROR] {name} failed: {e}")
            errors.append(f"{name}: {e}")
    if errors:
        raise RuntimeError("; ".join(errors))


if __name__ == "__main__":
    run()
