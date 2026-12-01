import os
from dotenv import load_dotenv

load_dotenv()

TG_TOKEN: str = os.getenv("TG_TOKEN", "")
TG_CHAT_ID: str = os.getenv("TG_CHAT_ID", "")

BITGET_BASE = "https://api.bitget.com"
PRODUCT_TYPE = "USDT-FUTURES"  # Bitget USDT 本位永續合約

# 監控週期設定：label 顯示用、api 傳給 Bitget（granularity）、window_sec 訊息說明用
INTERVALS = [
    {"label": "1h", "api": "1H", "window_sec": 3600, "interval_ms": 3_600_000},
]

VOL_MULTIPLIER: float = 5.0           # 成交量異常門檻（倍）（條件1）
PRICE_CHANGE_THRESHOLD: float = 0.05  # 價格波動門檻（5%，條件1用）
PRICE_CHANGE_STRONG: float = 0.10     # 價格波動門檻（10%，條件2用）

CONCURRENCY: int = 10                 # 同時進行中的 K 線請求上限
REQUESTS_PER_SEC: float = 15          # K 線請求速率上限（Bitget 公開行情約 20 次/秒/IP，留緩衝）

# 排除股票、ETF、貴金屬、原油等 RWA 合約（開盤跳空容易誤報）；想一起監控就改成 False
EXCLUDE_RWA: bool = True

# 不監控的交易對
EXCLUDED_SYMBOLS: set[str] = {
    "USDEUSDT",
    "USDCUSDT",
}

# 抓不到 K 線的幣超過這個比例時，視為連線異常並發 Telegram 警告
MAX_FAILED_RATIO: float = 0.2
