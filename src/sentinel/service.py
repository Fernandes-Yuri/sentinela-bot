"""Ponto de entrada do serviço braga-sentinel: plano de controle via Telegram.

F1 = controle aprovado (polling + ações). O analisador (carimbo de requests
e relatório diário) acopla aqui na sequência, chamando poller.suggest().
"""
from __future__ import annotations

import asyncio

from . import config, poller


def main() -> None:
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", config.BOT_TOKEN),
                              ("TELEGRAM_CHAT_ID", config.OWNER_CHAT_ID)) if not v]
    if missing:
        raise SystemExit(f"faltando no .env: {', '.join(missing)}")
    asyncio.run(poller.run_forever())


if __name__ == "__main__":
    main()
