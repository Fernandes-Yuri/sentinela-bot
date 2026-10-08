"""Relatório diário e sob demanda — consolida métricas do sistema e envia.

Métricas coletadas:
- Saúde do Gateway Local (127.0.0.1:8080/health) com latência
- Saúde do Banco de Dados RDS (PostgreSQL) e contagem de IPs bloqueados
- Recursos do sistema (Uso de disco, memória livre e uptime)
- Resumo de requisições e eventos do sentinela
"""
from __future__ import annotations

import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import httpx

from . import config


def get_disk_usage(path: str = "/") -> dict:
    """Coleta percentual usado e espaço livre do disco."""
    try:
        target = path if os.path.exists(path) else "."
        usage = shutil.disk_usage(target)
        free_gb = usage.free / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
        used_pct = round((usage.used / usage.total) * 100)
        return {
            "pct": used_pct,
            "free_gb": round(free_gb, 1),
            "total_gb": round(total_gb, 1),
            "text": f"{used_pct}% usado ({free_gb:.1f} GB livres)",
        }
    except Exception:
        return {"pct": 0, "free_gb": 0.0, "total_gb": 0.0, "text": "N/A"}


def get_mem_usage() -> dict:
    """Coleta percentual de memória usada e disponível via /proc/meminfo."""
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            vals: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    vals[parts[0].strip()] = int(parts[1].strip().split()[0])
            total_kb = vals.get("MemTotal", 0)
            avail_kb = vals.get("MemAvailable", 0)
            if total_kb > 0:
                used_kb = total_kb - avail_kb
                used_pct = round((used_kb / total_kb) * 100)
                avail_mb = round(avail_kb / 1024)
                return {
                    "pct": used_pct,
                    "avail_mb": avail_mb,
                    "text": f"{used_pct}% usada ({avail_mb} MB livres)",
                }
    except Exception:
        pass
    return {"pct": 0, "avail_mb": 0, "text": "N/A"}


def get_uptime_text() -> str:
    """Calcula uptime a partir de /proc/uptime."""
    try:
        uptime_file = Path("/proc/uptime")
        if uptime_file.exists():
            sec = float(uptime_file.read_text(encoding="utf-8").split()[0])
            days = int(sec // 86400)
            hours = int((sec % 86400) // 3600)
            mins = int((sec % 3600) // 60)
            parts: list[str] = []
            if days > 0:
                parts.append(f"{days} dia{'s' if days > 1 else ''}")
            if hours > 0:
                parts.append(f"{hours} h")
            parts.append(f"{mins} min")
            return ", ".join(parts)
    except Exception:
        pass
    return "N/A"


async def check_gateway_health(url: str = "http://127.0.0.1:8080/health") -> dict:
    """Verifica resposta e latência do endpoint de saúde do gateway."""
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(url)
            lat_ms = round((time.time() - t0) * 1000, 1)
            ok = r.status_code == 200
            return {
                "ok": ok,
                "status": r.status_code,
                "lat_ms": lat_ms,
                "text": f"{'✅' if ok else '❌'} HTTP {r.status_code} ({lat_ms} ms)",
            }
    except Exception as e:
        return {
            "ok": False,
            "status": 0,
            "lat_ms": 0,
            "text": f"❌ Indisponível ({type(e).__name__})",
        }


async def check_database_status() -> dict:
    """Verifica conectividade com RDS e quantidade de bloqueios ativos."""
    url = config.database_url()
    if not url:
        return {"ok": False, "blocked": 0, "text": "⚠️ DATABASE_URL não configurada"}
    try:
        conn = await asyncpg.connect(url, timeout=4.0)
        try:
            row = await conn.fetchrow(
                "SELECT COUNT(*) FROM security_blocked_ips WHERE blocked_until > NOW()"
            )
            blocked = row[0] if row else 0
            return {
                "ok": True,
                "blocked": blocked,
                "text": f"✅ Conectado ({blocked} bloqueios ativos)",
            }
        finally:
            await conn.close()
    except Exception as e:
        return {
            "ok": False,
            "blocked": 0,
            "text": f"❌ Falha de conexão ({type(e).__name__})",
        }


async def generate_daily_report(title: str = "📊 Relatório do Sistema — Sentinela Braga") -> str:
    """Gera o relatório completo consolidando saúde, sistema e tráfego."""
    tz_brt = timezone(timedelta(hours=-3))
    agora_brt = datetime.now(timezone.utc).astimezone(tz_brt).strftime("%d/%m/%Y %H:%M BRT")

    gw = await check_gateway_health()
    db = await check_database_status()
    disk = get_disk_usage()
    mem = get_mem_usage()
    uptime = get_uptime_text()

    linhas = [
        title,
        f"🕒 {agora_brt}",
        "",
        "🏥 Saúde dos Serviços:",
        f"• Gateway Local (8080): {gw['text']}",
        f"• Banco RDS: {db['text']}",
        "",
        "🖥️ Recursos da Instância:",
        f"• Disco: {disk['text']}",
        f"• Memória: {mem['text']}",
        f"• Uptime: {uptime}",
        "",
        "🔒 Segurança e Tráfego:",
        f"• Bloqueios em vigor: {db.get('blocked', 0)} IP(s)",
        "• Eventos F2: Middleware do gateway em implantação",
    ]
    return "\n".join(linhas)


def build_summary(day_stats: dict, prev_stats: dict | None = None) -> str:
    """Compatibilidade legada para formatação a partir de dicionário."""
    prev_stats = prev_stats or {}

    def vol(origem: str) -> str:
        n = int(day_stats.get(f"vol_{origem}", 0))
        if not prev_stats:
            return f"{n} req"
        return f"{n} req ({n - int(prev_stats.get(f'vol_{origem}', 0)):+d} vs ontem)"

    linhas = [
        "📊 Relatório diário — 07h",
        "",
        f"• Android: {vol('android')}",
        f"• PWA: {vol('pwa')}",
        f"• Portal: {vol('portal')} | Meta: {vol('meta')} | Scan bloqueado: {day_stats.get('scan_blocked', 0)}",
        "",
        f"• p95 global: {day_stats.get('p95_ms', 0)} ms | 5xx: {day_stats.get('n_5xx', 0)} | 4xx: {day_stats.get('n_4xx', 0)}",
        f"• Bloqueios ativos: {day_stats.get('blocked', 0)}",
        f"• Saúde: {day_stats.get('health_line', 'RDS ok')}",
    ]
    return "\n".join(linhas)
