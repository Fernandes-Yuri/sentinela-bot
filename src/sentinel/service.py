"""Ponto de entrada do serviço braga-sentinel: plano de controle via Telegram."""
from __future__ import annotations

import asyncio

from . import analyzer, config, poller, watchdog


async def run_all() -> None:
    # Inicia a rotina de envio diário às 07:00 BRT, analisador (60s) e watchdog preventivo (30s)
    scheduler_task = asyncio.create_task(poller.daily_report_loop())
    analyzer_task = asyncio.create_task(analyzer.analyzer_loop(interval_s=60))
    watchdog_task = asyncio.create_task(watchdog.watchdog_loop(interval_s=30))
    try:
        await poller.run_forever()
    finally:
        scheduler_task.cancel()
        analyzer_task.cancel()
        watchdog_task.cancel()


def main() -> None:
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", config.BOT_TOKEN),
                              ("TELEGRAM_CHAT_ID", config.OWNER_CHAT_ID)) if not v]
    if missing:
        raise SystemExit(f"faltando no .env: {', '.join(missing)}")
    asyncio.run(run_all())


if __name__ == "__main__":
    main()
