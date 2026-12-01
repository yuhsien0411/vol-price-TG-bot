import asyncio
import logging
import time
import aiohttp
from config import (
    BITGET_BASE,
    PRODUCT_TYPE,
    CONCURRENCY,
    REQUESTS_PER_SEC,
    EXCLUDED_SYMBOLS,
    EXCLUDE_RWA,
)

logger = logging.getLogger(__name__)


class _RateLimiter:
    """把請求平均分散，避免超過 Bitget 公開行情介面的每秒次數限制。"""

    def __init__(self, per_sec: float):
        self._gap = 1.0 / per_sec
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self._gap


async def _safe_get_json(
    session: aiohttp.ClientSession,
    url: str,
    params: dict,
    endpoint: str,
) -> dict:
    """安全抓取 JSON，連線/解析失敗時回傳空 dict。"""
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with session.get(url, params=params, timeout=timeout) as resp:
            if resp.status >= 400:
                body = await resp.text()
                logger.warning(
                    "Bitget %s HTTP 失敗 status=%s body=%s",
                    endpoint,
                    resp.status,
                    body[:300],
                )
                return {}
            data = await resp.json()
            return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Bitget %s 連線或解析失敗: %s", endpoint, exc)
        return {}


def _extract_data_list(data: dict, endpoint: str) -> list:
    """驗證 Bitget 回應格式（code == "00000"），失敗時回傳空陣列避免中斷掃描。"""
    if not isinstance(data, dict) or not data:
        return []

    if data.get("code") != "00000":
        logger.warning(
            "Bitget %s 回傳失敗 code=%s msg=%s",
            endpoint,
            data.get("code"),
            data.get("msg", ""),
        )
        return []

    rows = data.get("data")
    if not isinstance(rows, list):
        logger.warning("Bitget %s 回應缺少 data 或格式異常", endpoint)
        return []
    return rows


async def get_usdt_perpetual_symbols(session: aiohttp.ClientSession) -> list[str]:
    """取得所有正常交易中的 USDT 永續合約；EXCLUDE_RWA 為 True 時排除股票、商品等 RWA 合約。"""
    url = f"{BITGET_BASE}/api/v2/mix/market/contracts"
    data = await _safe_get_json(session, url, {"productType": PRODUCT_TYPE}, "contracts")

    symbols: list[str] = []
    rwa_skipped = 0
    for item in _extract_data_list(data, "contracts"):
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        if not (
            isinstance(symbol, str)
            and symbol.endswith("USDT")
            and item.get("symbolStatus") == "normal"
            and item.get("symbolType") == "perpetual"
            and symbol not in EXCLUDED_SYMBOLS
        ):
            continue
        if EXCLUDE_RWA and item.get("isRwa") == "YES":
            rwa_skipped += 1
            continue
        symbols.append(symbol)

    if rwa_skipped:
        logger.info("已排除 %d 個 RWA 合約（股票、商品等）", rwa_skipped)
    return symbols


async def get_tickers_24h(session: aiohttp.ClientSession) -> dict[str, dict]:
    """一次取回所有 USDT 永續合約的 24 小時行情（change24h 為小數，0.05 = 5%）。"""
    url = f"{BITGET_BASE}/api/v2/mix/market/tickers"
    data = await _safe_get_json(session, url, {"productType": PRODUCT_TYPE}, "tickers")

    ticker_map: dict[str, dict] = {}
    for item in _extract_data_list(data, "tickers"):
        if isinstance(item, dict) and isinstance(item.get("symbol"), str):
            ticker_map[item["symbol"]] = item
    return ticker_map


async def _fetch_klines_one(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    limiter: _RateLimiter,
    symbol: str,
    interval: str,
    limit: int = 3,
) -> list:
    """
    抓單一幣種的 K 線資料。
    回傳格式（每根）：[startTime, open, high, low, close, baseVolume, quoteVolume]
    由新到舊排列（index 0 = 最新/目前這根，index 1 = 前一根已收），與 main.py 的判斷邏輯一致。
    """
    url = f"{BITGET_BASE}/api/v2/mix/market/candles"
    params = {"symbol": symbol, "productType": PRODUCT_TYPE, "granularity": interval, "limit": limit}
    async with semaphore:
        for attempt in range(3):
            await limiter.wait()
            timeout = aiohttp.ClientTimeout(total=20)
            async with session.get(url, params=params, timeout=timeout) as resp:
                if resp.status == 429:  # 被限流：稍等再試
                    await asyncio.sleep(1 + attempt)
                    continue
                data = await resp.json()
            rows = data.get("data") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                return []
            return sorted(rows, key=lambda k: int(k[0]), reverse=True)
    return []


async def fetch_all_klines(
    session: aiohttp.ClientSession,
    symbols: list[str],
    interval: str,
) -> dict[str, list]:
    """並行抓取所有幣種的 K 線，回傳 {symbol: klines_list}。"""
    semaphore = asyncio.Semaphore(CONCURRENCY)
    limiter = _RateLimiter(REQUESTS_PER_SEC)

    async def fetch_one(sym: str):
        try:
            klines = await _fetch_klines_one(session, semaphore, limiter, sym, interval)
            return sym, klines
        except Exception as exc:
            logger.debug("抓取 %s [%s] K 線失敗: %s", sym, interval, exc)
            return sym, []

    pairs = await asyncio.gather(*[fetch_one(sym) for sym in symbols])
    return dict(pairs)
