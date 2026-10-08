"""Ponto de entrada do serviço braga-sentinel: plano de controle via Telegram."""
from __future__ import annotations

import asyncio

from . import analyzer, config, poller


async def run_all() -> None:
    # Inicia a rotina de envio diário às 07:00 BRT e o analisador de anomalias (60s)
    scheduler_task = asyncio.create_task(poller.daily_report_loop())
    analyzer_task = asyncio.create_task(analyzer.analyzer_loop(interval_s=60))
    try:
        await poller.run_forever()
    finally:
        scheduler_task.cancel()
        analyzer_task.cancel()


def main() -> None:
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", config.BOT_TOKEN),
                              ("TELEGRAM_CHAT_ID", config.OWNER_CHAT_ID)) if not v]
    if missing:
        raise SystemExit(f"faltando no .env: {', '.join(missing)}")
    asyncio.run(run_all())


if __name__ == "__main__":
    main()
