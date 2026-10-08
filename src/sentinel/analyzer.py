"""Analisador de eventos e tráfego em tempo real — Sentinela Braga.

Executa a cada 60s inspecionando requisições recentes em `security_request_events`:
- Camada 1: Assinaturas de ataque conhecido (SQLi, path traversal, scans, UAs suspeitos)
- Camada 2: Desvios comportamentais (burst de requisições, picos de erro)
- Dispara sugestões de ação com botões interativos no Telegram via poller.suggest()
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import asyncpg

from . import behavioral, config, poller, signatures

COOLDOWN_S = 900  # 15 minutos de cooldown por IP/motivo
_alert_history: dict[tuple[str, str], float] = {}
_last_processed_ts: datetime | None = None

IGNORABLE_IPS = {"127.0.0.1", "::1", "localhost", "unknown", "-"}


def should_alert(ip: str, motivo: str) -> bool:
    """Garante cooldown de 15 minutos e ignora IPs locais ou desconhecidos."""
    if ip in IGNORABLE_IPS:
        return False
    key = (ip, motivo)
    now = time.time()
    last = _alert_history.get(key, 0)
    if now - last < COOLDOWN_S:
        return False
    _alert_history[key] = now
    return True


async def check_recent_events(window_minutes: int = 5) -> list[dict]:
    """Consulta eventos recentes e avalia assinaturas e comportamento."""
    url = config.database_url()
    if not url:
        return []

    global _last_processed_ts
    findings: list[dict] = []

    try:
        conn = await asyncpg.connect(url, timeout=4.0)
        try:
            now_utc = datetime.now(timezone.utc)
            since_ts = _last_processed_ts or (now_utc - timedelta(minutes=window_minutes))

            rows = await conn.fetch(
                """
                SELECT id, occurred_at, ip, route, method, status, duration_ms, signal, source
                FROM security_request_events
                WHERE occurred_at > $1
                ORDER BY occurred_at ASC
                LIMIT 500
                """,
                since_ts,
            )

            if not rows:
                return []

            _last_processed_ts = rows[-1]["occurred_at"]
            events = [dict(r) for r in rows]

            # 1. Camada 1: Assinaturas estáticas em rotas
            for ev in events:
                ip = ev.get("ip") or "-"
                route = ev.get("route") or ""
                signal = ev.get("signal") or "normal"
                status = int(ev.get("status", 200))

                match = signatures.match_signature(route)
                if match:
                    nivel, motivo = match
                    if should_alert(ip, motivo):
                        findings.append({
                            "nivel": nivel,
                            "tipo": "ban_ip",
                            "alvo": ip,
                            "motivo": motivo,
                            "contexto": [
                                f"IP: {ip}",
                                f"Rota: {route} (HTTP {status})",
                                f"Sinal: {signal}",
                            ],
                        })

                # Alertas para sinais críticos de segurança
                if signal in ("uid_mismatch", "forbidden_resource"):
                    motivo = f"Sinal crítico: {signal} em {route}"
                    if should_alert(ip, motivo):
                        findings.append({
                            "nivel": "CRIT",
                            "tipo": "ban_ip",
                            "alvo": ip,
                            "motivo": motivo,
                            "contexto": [
                                f"IP: {ip}",
                                f"Rota: {route}",
                                f"Status: HTTP {status}",
                            ],
                        })

            # 2. Camada 2: Análise comportamental em lote
            behavioral_findings = behavioral.score_window(events)
            for bf in behavioral_findings:
                ip = bf.get("ip") or "-"
                motivo = bf.get("motivo") or "comportamento anômalo"
                if should_alert(ip, motivo):
                    findings.append({
                        "nivel": bf.get("nivel", "WARN"),
                        "tipo": "ban_ip",
                        "alvo": ip,
                        "motivo": motivo,
                        "contexto": [
                            f"IP: {ip}",
                            f"Detecção: {motivo}",
                            f"Total requisições: {bf.get('n', 0)}",
                        ],
                    })

            return findings
        finally:
            await conn.close()
    except Exception:
        return []


async def process_and_notify() -> int:
    """Executa uma rodada de verificação e dispara sugestões via Telegram."""
    findings = await check_recent_events()
    count = 0
    for f in findings:
        try:
            await poller.suggest(
                tipo=f["tipo"],
                alvo=f["alvo"],
                motivo=f["motivo"],
                contexto=f["contexto"],
            )
            count += 1
        except Exception:
            pass
    return count


async def analyzer_loop(interval_s: int = 60) -> None:
    """Loop contínuo que roda a cada 60s monitorando anomalias na API."""
    while True:
        try:
            await process_and_notify()
        except asyncio.CancelledError:
            break
        except Exception:
            pass
        await asyncio.sleep(interval_s)
