# Bitget 永續合約異常通知機器人

依 **1 小時（1h）K 線**掃描 Bitget 所有 USDT 永續合約（預設排除股票、商品等 RWA 合約），符合條件即發送 Telegram 通知。

可以用兩種方式執行：

- **GitHub Actions（免費、不用主機）**：每小時第 7 分鐘左右自動掃描一次（GitHub 排程常延遲幾分鐘）。
- **本機或開發板常駐**：每小時整點（Asia/Taipei）掃描。

> 為什麼不是 Bybit：GitHub Actions 的機器在美國，Bybit 與幣安都會擋美國 IP（403／451），Bitget 不會。

## 觸發條件（1h K 判斷）

| 條件 | 說明 |
|------|------|
| 價格+成交量異常 | 最新已收 K 漲跌幅（絕對值）≥ **5%** 且成交量 ≥ 前一根已收 K 的 **5 倍** |
| 強價格異常 | 最新已收 K 開盤→收盤漲跌幅（絕對值）≥ **10%** |

任一成立即通知；兩者同時成立會標記 🔥。

## 訊息範例

```
🚨 Bitget 成交量異常【1h】共 1 個
────────────────────
⚡MELANIAUSDT  11.6x   0.05509  +6.1%  24h +22.3%
```

```
📊 Bitget 價格異常【1h】共 2 個
────────────────────
TRUMPUSDT  ▲17.6%  0.8693→1.0222  24h +48.3%
COAIUSDT  ▼13.8%  0.2317→0.1998  24h +17.0%
```

連不上 Bitget 或大量 K 線抓取失敗時，會改發 ⚠️ 警告訊息，GitHub Actions 該次執行也會標示失敗。

## 專案結構

```
├── main.py                      # 主程式：掃描邏輯（常駐 / --once / --dry-run）
├── bitget_api.py                # Bitget API 非同步抓取（含請求速率限制）
├── notifier.py                  # Telegram 發送
├── config.py                    # 設定（讀取 .env）
├── .github/workflows/scan.yml   # GitHub Actions 每小時排程
├── .env                         # 金鑰（不可上傳 Git）
├── requirements.txt
└── docs/
    └── README.md
```

## 部署到 GitHub Actions

1. 到 repo 的 **Settings → Secrets and variables → Actions → New repository secret**，新增：
   - `TG_TOKEN`：BotFather 取得的 Token
   - `TG_CHAT_ID`：群組或頻道的 Chat ID
2. 把程式推到 **預設分支（main）**。GitHub 只會執行預設分支上的排程。
3. 到 **Actions → Bitget 1h 異常掃描 → Run workflow** 手動跑一次確認。

注意事項：

- GitHub 的排程常延遲幾分鐘，偶爾會漏跑一次。
- 推上去後，如果 Actions 頁面一直沒有出現 `schedule` 觸發的執行紀錄，代表排程沒登記成功：到 Actions → 這個 workflow → 右上「⋯」→ Disable workflow 再 Enable，或修改 cron 時間重新推一次。
- 公開 repo 連續 60 天沒有 commit，排程會被自動停用，到 Actions 頁面重新啟用即可。
- 排程失敗時，GitHub 會寄信給最後修改這個 workflow 的帳號。

## 本機或開發板執行

```bash
pip install -r requirements.txt
python main.py                    # 常駐，每小時整點掃描
python main.py --once             # 只掃描一次
python main.py --once --dry-run   # 只掃描一次，訊息印在畫面上不發送
```

需要 Python 3.10 以上。

## 環境變數（.env）

```
TG_TOKEN=<BotFather 取得的 Token>
TG_CHAT_ID=<群組或頻道的 Chat ID>
```

## 調整設定

編輯 `config.py`：

| 參數 | 預設值 | 說明 |
|------|--------|------|
| `VOL_MULTIPLIER` | `5.0` | 成交量倍數門檻（條件1） |
| `PRICE_CHANGE_THRESHOLD` | `0.05` | 漲跌幅門檻（5%，條件1） |
| `PRICE_CHANGE_STRONG` | `0.10` | 漲跌幅門檻（10%，條件2，不看成交量） |
| `EXCLUDE_RWA` | `True` | 排除股票、ETF、貴金屬、原油等 RWA 合約 |
| `EXCLUDED_SYMBOLS` | USDE、USDC | 不監控的交易對 |
| `CONCURRENCY` | `10` | 同時進行中的 K 線請求上限 |
| `REQUESTS_PER_SEC` | `15` | K 線請求速率上限（Bitget 公開行情約 20 次/秒） |
| `MAX_FAILED_RATIO` | `0.2` | 抓不到 K 線的幣超過這個比例就發警告 |
