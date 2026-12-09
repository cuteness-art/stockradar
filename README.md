# 強勢股新聞雷達 (免費自用版 v3.2)

零伺服器費用、免編譯的台美股收盤強勢股、盤後追蹤、熱門族群與新聞儀表板。

> 台股資料來自證交所／櫃買中心 OpenAPI 的**收盤後**日成交資訊，每個交易日 15:45 更新一次，並非即時盤中報價。頁面上的「資料日期」才是實際交易日。

## 目錄結構
- `index.html`：純靜態前端介面（Vue 3.5.13 + Tailwind CSS CDN，含 CSP 與外部連結協議過濾）
- `scripts/fetch_tw_market.py`：抓取上市＋上櫃收盤資料、日韓股代表標的與大盤指數
- `scripts/fetch_us_global.py`：抓取美股追蹤清單成交值排行與全球市值排行（含動態匯率與 YTD 計算）
- `scripts/fetch_news.py`：抓取鉅亨網、TrendForce 新聞並自動萃取熱門族群與指標主流股
- `scripts/run_all.py`：統一執行入口（任一任務失敗會回傳非 0，Actions 顯示紅燈）
- `.github/workflows/update_data.yml`：GitHub Actions 自動排程設定（最小權限、防並發衝突、env 隔離參數）
- `data/*.json`：前端讀取的資料檔（`stock_names.json` 為代碼對照表，供新聞腳本使用）

## 首次啟用（GitHub Pages + Actions）
1. 將整個資料夾推送至 GitHub 新 repo（若為全新 repo，可連同本包內乾淨的空結構 `data/*.json` 一併上傳；若為既有 repo，請略過 `data/` 以免覆蓋歷史紀錄）。
2. 到 repo 的 **Settings → Pages**，將 Source 設為 **Deploy from a branch**（`main` / `/ (root)`）。
3. 到 **Actions** 頁籤手動執行 **Update StockRadar Data**，選擇 `task: all`（會依序建立 `stock_names.json`、抓取台美股與新聞）。
4. 確認該次執行為綠燈，且隨後有觸發 `pages-build-deployment` 完成網站部署。

## 本機測試
```bash
pip install -r requirements.txt
python scripts/run_all.py --task all
python -m http.server 8000 --bind 127.0.0.1
```
開啟瀏覽器前往 `http://localhost:8000` 即可預覽。
