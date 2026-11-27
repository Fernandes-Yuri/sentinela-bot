"""Notificador Telegram — httpx direto, timeout curto, dedup/cooldown.

Segredos vêm do ambiente do servidor (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).
Nunca imprime token em log. Cooldown padrão: mesma (nivel, motivo, ip)
só reenvia após 15 min. Falha de envio nunca quebra o analisador.
"""
from __future__ import annotations

import asyncio
import os
import time

import httpx

COOLDOWN_S = 900
_TIMEOUT = 3.0
_last_sent: dict[tuple[str, str, str], float] = {}


ICON = {"INFO": "ℹ️", "WARN": "⚠️", "CRIT": "🚨"}


def format_alert(nivel: str, titulo: str, quando: str, linhas: list[str],
                 acao: str = "Alerta informativo automático", api: str = "/health ok") -> str:
    """Monta alerta estruturado em seções (título, evidências, modo)."""
    cabeca = f"{ICON.get(nivel, 'ℹ️')} {nivel} — Sentinela Braga"
    tempo = f"🕒 {quando}\n" if quando else ""
    corpo = "\n".join(f"• {ln}" for ln in linhas)
    return f"{cabeca}\n\n{titulo}\n{tempo}\n{corpo}\n\n• Status: {acao}"


def send(nivel: str, titulo: str, detalhe: str, ip: str = "-") -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        return False
    key = (nivel, titulo, ip)
    now = time.time()
    if now - _last_sent.get(key, 0) < COOLDOWN_S:
        return False
    icon = ICON.get(nivel, "ℹ️")
    texto = f"{icon} {nivel} — Sentinela Braga\n{titulo}\n{detalhe[:800]}\n• IP: {ip}"
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        r = httpx.get(url, timeout=_TIMEOUT, params={
            "chat_id": chat,
            "text": texto,
            "disable_web_page_preview": True,
        })
        ok = r.status_code == 200
        if ok:
            _last_sent[key] = now
        return ok
    except Exception:
        return False


async def send_async(nivel: str, titulo: str, detalhe: str, ip: str = "-") -> bool:
    """Envia o alerta sem bloquear o event loop do watchdog.

    `send` usa httpx.get (sincrono); em contextos async use esta versao,
    que roda a chamada em uma thread com timeout explicito.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(send, nivel, titulo, detalhe, ip),
            timeout=_TIMEOUT + 2.0,
        )
    except Exception:
        return False
