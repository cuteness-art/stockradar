# 修改說明（v3.2 整合修正版）

本版本包含 v3.1 的架構修正，並進一步修復跨檔案聯動漏洞與前端細節問題。

## v3.2 新增修正重點

### 後端腳本
1. **`scripts/fetch_news.py`**
   - 支援鉅亨網常見的 `(2330-TW)`、`(2330.TW)`、`(3363-TWO)` 等括號格式，不再漏抓台股指標股，同時排除 `-US` 等外股格式。
   - 混合中英文題材詞（如 `IC設計`、`邊緣AI`、`客製化AI晶片`）全面啟用不分大小寫與首尾英數字邊界比對。
   - 僅在 `stock_names.json` 已有資料時重寫既有 `hot_clusters.json` 標籤並過濾非股票代碼，避免 `news` 先於 `tw` 執行時把歷史名稱洗成裸代碼。
   - 在 `tw_news.json` 與 `hot_clusters.json` 同步輸出 `fetch_status` 與 `failed_sources`，供前端提示來源異常；並防呆 `items: null` 回應格式。
2. **`scripts/fetch_tw_market.py`**
   - `parse_twse_float()` 遇到「除息」「除權」等非數值字串時回傳 `None`（漲跌補 `0.0`），不再把除權息當日的熱門股整檔略過。
   - `parse_market_date()` 額外相容 `115/5/7` 等未補零之斜線／連字號日期格式。
   - `stock_names.json` 改為與既有對照表合併寫入，避免上櫃抓取失敗當天清空所有上櫃股名稱。
   - 指數與日韓股改為逐檔容錯：單一標的失敗即沿用上次結果並於 `stale_sections` 明確標示；上櫃未納入時新增 `coverage_note` 說明原因。
3. **`scripts/fetch_us_global.py`**
   - 美股與全球市值抓取全敗時改為拋出 `RuntimeError`（Actions 顯示紅燈），不再靜默吞錯；兩者分開捕獲，確保單邊失敗不影響另一邊更新。
   - 歷史資料區間由 `1y` 改為 `2y`，並改依最新交易日年度計算 YTD，徹底消除 12 月底跨年與時區錯位誤差。
   - 排序後直接寫入固定 `rank` 欄位。
4. **`.github/workflows/update_data.yml`**
   - 台股排程由 `15:30` 調整為 `15:45`（UTC `45 7 * * 1-5`），錯開每半小時新聞排程，並留緩衝時間給櫃買中心更新。
   - 改為 `git add -A -- data/`，移除 `git pull --rebase` 後的 `|| true`，避免衝突被靜默忽略。

### 前端介面（`index.html`）
1. 修正 `staleText()` 判斷式，即使 `data_as_of` 為空仍會顯示上櫃未取得警告，並優先顯示 `coverage_note` 具體原因。
2. 「台股新聞」與「熱門族群」分頁串接 `failed_sources`／`fetch_status` 黃色異常提示與更新時間顯示。
3. 「全球市值」搜尋企業時保留原始真實全球排名（`_rank`），不再誤顯示為第 1 名。
4. 統一國際市場（「美股排行」與「全球市值」）採綠漲紅跌並加註說明；台股與日韓市場維持紅漲綠跌。
5. 點擊「子產業提及排行」改以完整題材名稱篩選，避免只取空白前第一段造成誤命中。
6. 爆量欄位向下相容 `vol_surge ?? buy_vol_surge`；移除每秒觸發重繪的倒數計時器，改為分頁前景時每 5 分鐘靜默背景更新。

### 初始資料檔（`data/*.json`）
- 內附乾淨且符合 v3.2 格式的空結構初始 JSON（不含假範例新聞，避免永久殘留在 `hot_clusters.json`）。
- 全新 repo 可整包直接上傳；若為既有 repo，請勿覆蓋原本的 `data/` 資料夾。

## 上線至 GitHub 後仍須實測確認項目
1. 首次手動執行 Actions（`task: all`），查看 log 確認櫃買中心 `TPEX_URL` 是否正常取得資料（無 `TPEx fetch failed`）。
2. 確認頁面的「資料日期」正常顯示（非 `-`）。
3. 確認 Actions bot commit 後，repo 的 `pages-build-deployment` 有自動觸發並更新網頁內容。
