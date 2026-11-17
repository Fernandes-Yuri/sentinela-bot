"""Watchdog preventivo de recursos (RAM, pool de banco e latência) — Sentinela Braga."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

import httpx

from . import config, daily_report, poller

COOLDOWN_S = 900  # 15 minutos por tipo de alerta
RAM_WARN_PCT = 80
RAM_CRIT_PCT = 90
READY_LAT_WARN_MS = 1500.0
CONSECUTIVE_THRESHOLD = 2

_last_alert: dict[str, float] = {}


class WatchdogState:
    """Mantém contadores de falhas consecutivas entre rodadas do watchdog."""

    def __init__(self) -> None:
        self.db_saturated_streak = 0
        self.ready_degraded_streak = 0


def _can_alert(key: str, now: Optional[float] = None) -> bool:
    ts = time.time() if now is None else now
    prev = _last_alert.get(key, 0.0)
    if ts - prev < COOLDOWN_S:
        return False
    _last_alert[key] = ts
    return True


def evaluate_metrics(
    mem: Dict[str, Any],
    stats: Optional[Dict[str, Any]],
    ready_ok: bool,
    ready_lat_ms: float,
    state: WatchdogState,
) -> List[Dict[str, str]]:
    """Avalia métricas coletadas e retorna lista de alertas preventivos."""
    alerts: List[Dict[str, str]] = []

    mem_pct = int(mem.get("pct", 0) or 0)
    avail_mb = mem.get("avail_mb", 0)
    if mem_pct >= RAM_CRIT_PCT:
        alerts.append({
            "key": "ram_crit",
            "nivel": "CRIT",
            "msg": f"🚨 CRIT — RAM da EC2 em {mem_pct}% ({avail_mb} MB livres). Risco iminente de OOM Kill.",
        })
    elif mem_pct >= RAM_WARN_PCT:
        alerts.append({
            "key": "ram_warn",
            "nivel": "WARN",
            "msg": f"⚠️ WARN — RAM da EC2 em {mem_pct}% ({avail_mb} MB livres). Monitorar pressão de memória.",
        })

    if stats:
        db_pool = stats.get("db_pool") or {}
        max_conns = int(db_pool.get("max_connections", 0) or 0)
        size = int(db_pool.get("size", 0) or 0)
        num_idle = int(db_pool.get("num_idle", 0) or 0)
        if max_conns > 0 and size >= max_conns and num_idle == 0:
            state.db_saturated_streak += 1
        else:
            state.db_saturated_streak = 0

        if state.db_saturated_streak >= CONSECUTIVE_THRESHOLD:
            alerts.append({
                "key": "db_pool_saturated",
                "nivel": "WARN",
                "msg": (
                    f"⚠️ WARN — Pool PostgreSQL do braga-edge saturado por {state.db_saturated_streak} "
                    f"ciclos seguidos (size={size}/{max_conns}, num_idle=0)."
                ),
            })

        active_conns = stats.get("active_http_connections")
        max_http = stats.get("max_concurrent_requests")
        if isinstance(active_conns, int) and isinstance(max_http, int) and max_http > 0:
            if active_conns >= int(max_http * 0.8):
                alerts.append({
                    "key": "edge_concurrency_high",
                    "nivel": "WARN",
                    "msg": (
                        f"⚠️ WARN — Concorrência no braga-edge alta: "
                        f"{active_conns}/{max_http} requisições simultâneas (>= 80%)."
                    ),
                })

    if not ready_ok or ready_lat_ms >= READY_LAT_WARN_MS:
        state.ready_degraded_streak += 1
    else:
        state.ready_degraded_streak = 0

    if state.ready_degraded_streak >= CONSECUTIVE_THRESHOLD:
        motivo = "endpoint /ready indisponível" if not ready_ok else f"latência /ready em {ready_lat_ms:.0f} ms"
        alerts.append({
            "key": "ready_degraded",
            "nivel": "CRIT" if not ready_ok else "WARN",
            "msg": f"⚠️ {'CRIT' if not ready_ok else 'WARN'} — Degradação detectada: {motivo} ({state.ready_degraded_streak} ciclos).",
        })

    return alerts


async def fetch_edge_snapshot(
    base_url: str = "http://127.0.0.1:8080",
) -> tuple[Optional[Dict[str, Any]], bool, float]:
    """Consulta /api/internal/stats e /ready do braga-edge local."""
    stats: Optional[Dict[str, Any]] = None
    ready_ok = False
    ready_lat_ms = 0.0

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            try:
                r_stats = await client.get(f"{base_url}/api/internal/stats")
                if r_stats.status_code == 200:
                    stats = r_stats.json()
            except Exception:
                stats = None

            t0 = time.monotonic()
            try:
                r_ready = await client.get(f"{base_url}/ready")
                ready_lat_ms = (time.monotonic() - t0) * 1000.0
                ready_ok = r_ready.status_code == 200
            except Exception:
                ready_lat_ms = (time.monotonic() - t0) * 1000.0
                ready_ok = False
    except Exception:
        pass

    return stats, ready_ok, ready_lat_ms


async def watchdog_loop(interval_s: int = 30) -> None:
    """Loop contínuo do watchdog preventivo (RAM, pool e readiness)."""
    state = WatchdogState()
    while True:
        try:
            mem = daily_report.get_mem_usage()
            stats, ready_ok, ready_lat_ms = await fetch_edge_snapshot()
            alerts = evaluate_metrics(mem, stats, ready_ok, ready_lat_ms, state)
            for alert in alerts:
                if _can_alert(alert["key"]) and config.OWNER_CHAT_ID:
                    await poller.send_text(config.OWNER_CHAT_ID, alert["msg"])
        except Exception:
            pass
        await asyncio.sleep(interval_s)
