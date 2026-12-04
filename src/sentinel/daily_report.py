"""Relatório diário e sob demanda — consolida métricas do sistema e envia.

Métricas coletadas:
- Saúde do Gateway Local (127.0.0.1:8080/health) com latência
- Saúde do Banco de Dados RDS (PostgreSQL) e contagem de IPs bloqueados
- Recursos do sistema (Uso de disco, memória livre e uptime)
- Agregação de tráfego das últimas 24h a partir de security_request_events
- Custos estimados a partir do catálogo local de serviços (sem API de billing)
"""
from __future__ import annotations

import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import httpx

from . import backup_audit, config, cost_model, heartbeat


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
    """Verifica resposta e latência do endpoint de saúde (/health e /ready) do gateway."""
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(url)
            lat_ms = round((time.time() - t0) * 1000, 1)
            ok = r.status_code == 200

            # Prova de prontidão fim-a-fim (se rota base permitir)
            ready_info = ""
            if url.endswith("/health"):
                ready_url = url[:-7] + "/ready"
                try:
                    r_ready = await client.get(ready_url)
                    ready_info = f" · ready {'ok' if r_ready.status_code == 200 else str(r_ready.status_code)}"
                except Exception:
                    pass

            return {
                "ok": ok,
                "status": r.status_code,
                "lat_ms": lat_ms,
                "text": f"{'✅' if ok else '❌'} HTTP {r.status_code} ({lat_ms} ms{ready_info})",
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


async def collect_traffic_metrics(hours: int = 24) -> dict:
    """Coleta métricas agregadas de tráfego das últimas N horas em security_request_events."""
    url = config.database_url()
    if not url:
        return {"has_data": False, "error": "sem_db"}

    try:
        conn = await asyncpg.connect(url, timeout=4.0)
        try:
            stats_row = await conn.fetchrow(
                """
                SELECT
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE status >= 200 AND status < 300) AS n_2xx,
                    COUNT(*) FILTER (WHERE status >= 400 AND status < 500) AS n_4xx,
                    COUNT(*) FILTER (WHERE status >= 500) AS n_5xx,
                    COALESCE(ROUND(PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY duration_ms))::int, 0) AS p95_ms
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval
                """,
                str(hours),
            )

            total = stats_row["total"] if stats_row else 0
            if total == 0:
                return {
                    "has_data": False,
                    "total": 0,
                    "n_2xx": 0,
                    "n_4xx": 0,
                    "n_5xx": 0,
                    "p95_ms": 0,
                    "sources": {},
                    "top_routes": [],
                    "anomalies": [],
                }

            source_rows = await conn.fetch(
                """
                SELECT COALESCE(source, 'desconhecido') AS source, COUNT(*) AS count
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval
                GROUP BY source
                ORDER BY count DESC
                """,
                str(hours),
            )
            sources = {r["source"]: r["count"] for r in source_rows}

            route_rows = await conn.fetch(
                """
                SELECT route, COUNT(*) AS count
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval
                GROUP BY route
                ORDER BY count DESC
                LIMIT 3
                """,
                str(hours),
            )
            top_routes = [f"{r['route']} ({r['count']})" for r in route_rows]

            signal_rows = await conn.fetch(
                """
                SELECT signal, COUNT(*) AS count
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval AND signal != 'normal'
                GROUP BY signal
                ORDER BY count DESC
                LIMIT 3
                """,
                str(hours),
            )
            anomalies = [f"{r['signal']}: {r['count']}" for r in signal_rows]

            return {
                "has_data": True,
                "total": total,
                "n_2xx": stats_row["n_2xx"],
                "n_4xx": stats_row["n_4xx"],
                "n_5xx": stats_row["n_5xx"],
                "p95_ms": stats_row["p95_ms"],
                "sources": sources,
                "top_routes": top_routes,
                "anomalies": anomalies,
            }
        finally:
            await conn.close()
    except Exception as e:
        return {"has_data": False, "error": type(e).__name__}


async def generate_daily_report(title: str = "📊 Relatório do Sistema — Sentinela Braga") -> str:
    """Gera o relatório completo consolidando saúde, sistema e tráfego."""
    tz_brt = timezone(timedelta(hours=-3))
    agora_brt = datetime.now(timezone.utc).astimezone(tz_brt).strftime("%d/%m/%Y %H:%M BRT")

    gw = await check_gateway_health()
    db = await check_database_status()
    disk = get_disk_usage()
    mem = get_mem_usage()
    uptime = get_uptime_text()
    traffic = await collect_traffic_metrics(hours=24)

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
        "📈 Tráfego (últimas 24h):",
    ]

    if traffic.get("has_data"):
        linhas.append(f"• Total: {traffic['total']} req | p95: {traffic['p95_ms']} ms")
        linhas.append(f"• Status: 2xx: {traffic['n_2xx']} | 4xx: {traffic['n_4xx']} | 5xx: {traffic['n_5xx']}")
        src_parts = [f"{k}: {v}" for k, v in traffic.get("sources", {}).items()]
        if src_parts:
            linhas.append(f"• Origens: {' | '.join(src_parts)}")
        if traffic.get("top_routes"):
            linhas.append(f"• Top rotas: {', '.join(traffic['top_routes'])}")
        if traffic.get("anomalies"):
            linhas.append(f"• Sinais fora do padrão: {', '.join(traffic['anomalies'])}")
    else:
        err = traffic.get("error")
        if err:
            linhas.append(f"• Sem métricas ({err})")
        else:
            linhas.append("• 0 requisições registradas na janela")

    linhas.append("")
    linhas.append("🔒 Segurança:")
    linhas.append(f"• Bloqueios em vigor: {db.get('blocked', 0)} IP(s)")
    # DT-011: atraso/checkpoint do analisador visíveis (DT-013 soma erros)
    linhas.append(f"• Analisador: {heartbeat.linha()}")

    # Custos: estimativa pelo catálogo local de serviços — o SCP da Org nega
    # billing:GetCredits, então o bot não depende mais de API de faturamento.
    linhas.append("")
    linhas.extend(cost_model.format_daily_report_section())

    backup_summary = await backup_audit.get_backup_summary_for_daily_report()
    linhas.append("")
    linhas.append("📦 Backup Soberano (Cloudflare R2):")
    linhas.append(f"• {backup_summary['text']}")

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
        f"• Site: {vol('site')}",
        f"• Portal: {vol('portal')} | Meta: {vol('meta')} | Scan bloqueado: {day_stats.get('scan_blocked', 0)}",
        "",
        f"• p95 global: {day_stats.get('p95_ms', 0)} ms | 5xx: {day_stats.get('n_5xx', 0)} | 4xx: {day_stats.get('n_4xx', 0)}",
        f"• Bloqueios ativos: {day_stats.get('blocked', 0)}",
        f"• Saúde: {day_stats.get('health_line', 'RDS ok')}",
    ]
    return "\n".join(linhas)
