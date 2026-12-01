"""
Bitget 永續合約異常通知機器人
觸發條件（1h K 線判斷，門檻見 config.py）：
  1. 最新已收 K 線漲跌幅（開盤→收盤）絕對值 >= 5% 且成交量 >= 前一根已收 K 線的 5 倍
  2. 最新已收 K 線漲跌幅絕對值 >= 10%
執行方式：
  python main.py            常駐模式，每小時整點（Asia/Taipei）掃描一次（本機、開發板用）
  python main.py --once     只掃描一次就結束（GitHub Actions 排程用）
  python main.py --once --dry-run   只掃描並把訊息印在畫面上，不發送 Telegram
"""

import argparse
import asyncio
import logging
import sys
import time as _time
import aiohttp

from bitget_api import get_usdt_perpetual_symbols, get_tickers_24h, fetch_all_klines
from notifier import send_message
from config import (
    INTERVALS,
    VOL_MULTIPLIER,
    PRICE_CHANGE_THRESHOLD,
    PRICE_CHANGE_STRONG,
    MAX_FAILED_RATIO,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

EXCHANGE_NAME = "Bitget"
DRY_RUN = False

# 去重記憶：{"{symbol}_{interval_label}": candle_start_time}（常駐模式才有作用）
_alerted: dict[str, str] = {}


def _find_prev_candles(
    klines: list, interval_ms: int
) -> tuple[list | None, list | None]:
    """
    依照當前 UTC 時間計算預期的上一根已收盤 K 棒 startTime，
    從 klines 中找到正確的 curr 與 prev，避免時間競態。
    klines 需由新到舊排列。回傳 (curr, prev)，找不到時回傳 (None, None)。
    """
    now_ms = int(_time.time() * 1000)
    expected_start = (now_ms // interval_ms) * interval_ms - interval_ms

    for i, k in enumerate(klines):
        if int(k[0]) == expected_start:
            if i + 1 < len(klines):
                return k, klines[i + 1]
            return None, None

    return None, None

TG_MAX_CHARS = 3800  # Telegram 限制 4096，留緩衝
REQUEST_DELAY_SEC = 5


def _fmt_pct(value: float) -> str:
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.1f}%"


async def _notify(session: aiohttp.ClientSession, text: str) -> None:
    if DRY_RUN:
        print("\n----- [dry-run] Telegram 訊息 -----\n" + text, flush=True)
        return
    await send_message(session, text)


def _build_summaries(label: str, kind: str, rows: list[str]) -> list[str]:
    """
    將同一類別的多個幣種組成彙整訊息，超過 TG_MAX_CHARS 自動分頁。
    """
    total = len(rows)
    if kind == "volume":
        base_header = f"🚨 {EXCHANGE_NAME} 成交量異常【{label}】共 {total} 個"
    else:
        base_header = f"📊 {EXCHANGE_NAME} 價格異常【{label}】共 {total} 個"

    divider = "─" * 20

    pages: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for row in rows:
        if current_len + len(row) + 1 > TG_MAX_CHARS and current:
            pages.append(current)
            current = []
            current_len = 0
        current.append(row)
        current_len += len(row) + 1
    if current:
        pages.append(current)

    total_pages = len(pages)
    messages: list[str] = []
    for i, page_rows in enumerate(pages, 1):
        page_tag = f" ({i}/{total_pages})" if total_pages > 1 else ""
        header = base_header + page_tag
        body = "\n".join(page_rows)
        messages.append(f"{header}\n{divider}\n{body}")
    return messages


async def scan(target_intervals: list[dict]) -> bool:
    """
    掃描指定週期清單，抓 K 線 → 判斷條件 → 發彙整通知。
    target_intervals: INTERVALS 的子集（通常為 config 內設定的週期）。
    回傳 True 表示掃描正常完成；False 表示連線或資料異常（已發 Telegram 警告）。
    """
    labels = [cfg["label"] for cfg in target_intervals]
    logger.info("開始掃描：%s", ", ".join(labels))

    buckets: dict[str, dict[str, list[str]]] = {
        cfg["label"]: {"volume": [], "price": []} for cfg in target_intervals
    }
    healthy = True

    async with aiohttp.ClientSession() as session:
        symbols = await get_usdt_perpetual_symbols(session)
        if not symbols:
            logger.error("取不到合約清單，可能是 %s API 連線失敗或被擋", EXCHANGE_NAME)
            await _notify(session, f"⚠️ {EXCHANGE_NAME} 掃描失敗：取不到合約清單，可能是 API 連線失敗或被擋，本次未掃描。")
            return False

        tickers = await get_tickers_24h(session)
        logger.info("共 %d 個 USDT 永續合約", len(symbols))

        for interval_cfg in target_intervals:
            label        = interval_cfg["label"]
            api_interval = interval_cfg["api"]
            enable_volume = interval_cfg.get("enable_volume", True)

            klines_map = await fetch_all_klines(session, symbols, api_interval)

            failed = sum(1 for sym in symbols if len(klines_map.get(sym, [])) < 2)
            if failed / len(symbols) > MAX_FAILED_RATIO:
                healthy = False
                logger.error("%s：%d/%d 個幣抓不到 K 線", label, failed, len(symbols))
                await _notify(
                    session,
                    f"⚠️ {EXCHANGE_NAME} 掃描異常：{label} 有 {failed}/{len(symbols)} 個幣抓不到 K 線，本次結果可能不完整。",
                )

            triggered_count = 0
            for symbol in symbols:
                klines = klines_map.get(symbol, [])
                if len(klines) < 2:
                    continue

                # 以預期 startTime 定位已收盤 K 棒，避免整點邊界競態
                curr, prev = _find_prev_candles(klines, interval_cfg["interval_ms"])
                if curr is None or prev is None:
                    continue

                curr_vol    = float(curr[5])
                prev_vol    = float(prev[5])
                curr_open   = float(curr[1])
                curr_close  = float(curr[4])

                price_chg_raw = (curr_close - curr_open) / curr_open if curr_open else 0
                price_abs     = abs(price_chg_raw)

                # 條件 1：成交量 >= 前一根 VOL_MULTIPLIER 倍 且 價格波動 >= PRICE_CHANGE_THRESHOLD
                cond1 = (
                    prev_vol > 0
                    and curr_vol >= prev_vol * VOL_MULTIPLIER
                    and price_abs >= PRICE_CHANGE_THRESHOLD
                )
                # 條件 2：純價格波動 >= PRICE_CHANGE_STRONG，不看成交量
                cond2 = price_abs >= PRICE_CHANGE_STRONG

                if not (cond1 or cond2):
                    continue

                # 同一根 K 線內只通知一次
                dedup_key   = f"{symbol}_{label}"
                candle_time = curr[0]
                if _alerted.get(dedup_key) == candle_time:
                    continue
                _alerted[dedup_key] = candle_time

                triggered_count += 1
                ticker     = tickers.get(symbol, {})
                chg24h     = float(ticker.get("change24h", 0) or 0) * 100
                chg24h_str = _fmt_pct(chg24h)
                curr_chg_str = _fmt_pct(price_chg_raw * 100)
                vol_ratio    = curr_vol / prev_vol if prev_vol > 0 else 0
                direction    = "▲" if price_chg_raw >= 0 else "▼"
                pct_str      = f"{direction}{price_abs*100:.1f}%"
                dual_mark    = "🔥" if cond1 and cond2 else ("⚡" if cond1 else "")

                # 彙整邏輯：
                # - 成交量列表：cond1 成立的列（價格 >= 5% 且量 >= 5x）
                # - 價格列表：cond2 成立的列（價格 >= 10%）
                if cond1 and enable_volume:
                    buckets[label]["volume"].append(
                        f"{dual_mark}{symbol}  {vol_ratio:.1f}x"
                        f"   {curr_close}  {curr_chg_str}  24h {chg24h_str}"
                    )
                if cond2:
                    buckets[label]["price"].append(
                        f"{dual_mark}{symbol}  {pct_str}"
                        f"  {curr_open}→{curr_close}  24h {chg24h_str}"
                    )

            logger.info("%s：%d 個異常", label, triggered_count)

        for interval_cfg in target_intervals:
            label = interval_cfg["label"]
            for kind in ("volume", "price"):
                rows = buckets[label][kind]
                if not rows:
                    continue
                msgs = _build_summaries(label, kind, rows)
                for msg in msgs:
                    await _notify(session, msg)
                logger.info("已發送 %s %s 彙整（%d 個幣，%d 則）", label, kind, len(rows), len(msgs))

    logger.info("掃描完成")
    return healthy


def run_1h() -> None:
    _time.sleep(REQUEST_DELAY_SEC)
    asyncio.run(scan(INTERVALS))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"{EXCHANGE_NAME} 永續合約異常通知機器人")
    parser.add_argument("--once", action="store_true", help="只掃描一次就結束（GitHub Actions 用）")
    parser.add_argument("--dry-run", action="store_true", help="訊息只印在畫面上，不發送 Telegram")
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    DRY_RUN = args.dry_run

    if args.once:
        ok = asyncio.run(scan(INTERVALS))
        sys.exit(0 if ok else 1)

    from apscheduler.schedulers.blocking import BlockingScheduler

    scheduler = BlockingScheduler(timezone="Asia/Taipei")

    scheduler.add_job(run_1h, "cron", minute=0, id="job_1h")

    logger.info("排程啟動（時區：Asia/Taipei）")
    logger.info("  1h K：每小時整點")
    logger.info("啟動不立即播報，等待下一次排程時間...")
    logger.info("按 Ctrl+C 可安全結束程式")

    try:
        scheduler.start()
    except KeyboardInterrupt:
        logger.info("收到 Ctrl+C，正在關閉排程器...")
        scheduler.shutdown(wait=False)
        logger.info("已結束")
